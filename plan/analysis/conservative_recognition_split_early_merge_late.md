# Conservative recognition: split early, merge late

**Date:** 2026-11-30

**Status:** analysis; non-binding evidence for D167. The binding contract is
[entity identity §3](../designs/entity_identity_and_retrieval_design.md#3-identity-cascade-amends-d17-t0-as-verdict).

> **Superseded in part by D171 (2026-12-07).** What this analysis says about a
> document that holds two entities for one name (§6 point 5, §7, §8.1, §10
> failure 4 and the review notes in §12: replay is disabled and later mentions
> mint), about an anchor having to be valid for replay, and about a merged
> entity's row being ignored no longer holds. The first `conv-42` ingestion
> showed that ordinary parallel ingestion reaches that state and then mints
> once per mention. Current rule and reasoning:
> [one entity per document and name](one_entity_per_document_and_name.md).
>
> **Superseded in part by D172 (2026-12-08).** §10 failure 9 and its residual
> cases assume that a fragment reaches the merge job spanning one document, so
> that D166's hub guard cannot refuse it. The first `conv-42` ingestion showed
> entities of a speaker passing the cap before they were compared with each
> other, and the guard then recorded five refusals of pairs between them that
> had cleared the merge bar. Two entities with the
> same canonical name are now exempt from the hub guard and merge at their own
> bar: [same-name merge bar](same_name_merge_bar.md).

## 1. The question in plain language

Every time a document mentions a name, the engine must decide which real-world
thing the name refers to. This decision is called **recognition**. Recognition
either attaches the mention to an entity that already exists (a **match**) or
creates a new entity (a **mint**). Recognition happens once per mention, while
the document is being ingested, with whatever evidence exists at that moment.

A second mechanism can later decide that two existing entities are the same
thing and join them. That is a **merge**. Merges run after more evidence has
accumulated, are recorded as reversible merge events, and can be undone with
`unmerge`. In this repository the merge side is being redesigned in parallel as
D166: a periodic job checks entities that need an identity check, nominates
candidate pairs by name and embedding similarity, asks System One Jev for a
calibrated same / different / insufficient verdict, and applies the merge
automatically when auto-merge is enabled.

The two mechanisms can make opposite errors:

- A **false match** at recognition attaches a mention of person B to person A.
  The mention is written directly onto A. No merge event exists, so `unmerge`
  cannot separate it again. The only repair today is to resolve the mention
  again, which in practice means re-ingesting the document into a fresh store.
- A **false split** at recognition creates an extra entity for a thing that
  already had one. The registry temporarily holds two pieces of one referent.
  A later merge can join them, and that merge can itself be undone.

D100 (2026-08-31) chose to prefer false matches: when recognition is unsure, it
reuses the most relevant existing candidate. D167 reverses that preference.
When recognition is unsure, it creates a new entity, and D166's periodic,
reversible, Jev-decided merge consolidates it later. This analysis explains why
the preference made sense under D100, what has changed since, which
alternatives were considered, what the change costs, and how it is qualified on
LoCoMo in the shared D166/D167 qualification run.

## 2. How recognition works today

Recognition is the `CascadeResolver` in
[`src/rememberstack/spine/resolver.py`](../../src/rememberstack/spine/resolver.py).
It is a cascade of tiers (D17, D95):

1. **Candidate generation.** T0 looks up the exact normalized name, T1 finds
   similar spellings with PostgreSQL trigram similarity, and T2 finds
   similar-sounding names with Daitch-Mokotoff phonetic codes. Together they
   return at most `blocking_limit=10` existing entities, the **candidate
   snapshot**. These tiers only propose candidates; none of them decides.
2. **Candidate-free mint.** If no candidate is found, the resolver mints.
3. **T3.** If there is exactly one candidate and it has a current profile
   embedding (a vector built from the entity's name, summary and salient
   facts), the resolver embeds the mention together with its claim and accepts
   the candidate when the cosine similarity is at least
   `ResolutionThresholds.t3_accept` (0.88). T3 never accepts when several
   candidates exist or when the candidate has no current profile.
4. **T4.** Everything else goes to one call on the configured simple
   generative model. D100 tells that model: "Compatible facts favor match;
   missing overlap and different topics do not prove distinct identity. `new`
   requires positive evidence ... If several candidates remain compatible,
   choose the first candidate." The model returns `match(candidate_id)` or
   `new`, a confidence and a rationale. Confidence is recorded but never
   changes the outcome.
5. **Document-local replay (D102).** After a T4 match inside one document,
   later mentions of the exact same normalized name in the same document reuse
   that entity without any model call. They are recorded as T0 decisions that
   point at the source T4 decision.

A `new` result also writes `supported_different` rows in
`resolution_exclusions`: hard "these are not the same" constraints between the
new entity and every supplied candidate. Convergence never merges a pair with
an effective exclusion.

## 3. Why D100 chose match bias

D100 was a reaction to a measured failure of its predecessor. D99 let T4 answer
`insufficient_evidence` and minted a provisional, merge-eligible fragment for
each uncertain mention. Convergence was supposed to join the fragments after
profiles were published. In a completed LoCoMo `conv-26` run on D99
(see [`binary_match_biased_t4.md`](binary_match_biased_t4.md)):

| Diagnostic | D99 result |
| --- | ---: |
| Active entities | 610 |
| Active entities named Caroline | 313 |
| Active entities named Melanie | 268 |
| T3 accepts | 0 |
| Provisional `insufficient_evidence` mints | 581 |

Conversation `conv-26` has two speakers, Caroline and Melanie. The model kept
seeing compatible but topically different facts (an adoption claim against a
profile about art or counselling) and, correctly, refused to call that proof.
But each refusal created another active entity, more candidates disabled T3,
and the convergence step that should have repaired it formed only small
components: automatic merge was disabled without a calibration, and one
person's unrelated life topics are not close in embedding space. No merge ever
ran in that run.

D100's diagnosis was therefore right **for the system it had**: uncertainty
that grows the registry and is never repaired is worse than uncertainty that
collapses into reuse. With match bias, the same conversation produced 24
entities, including exactly one Caroline and one Melanie
([`document_local_t0_anchor.md`](document_local_t0_anchor.md)). D100 recorded
the price openly: "False merges become the principal risk."

## 4. What has changed

### 4.1 The risk D100 accepted has materialized in production

The owner's private hosted deployment (referred to here as the hosted brain;
only aggregate numbers are reported) shows the cost of match bias at scale.
Active resolution decisions in force:

| Method and outcome | Decisions |
| --- | ---: |
| T0 replay (all are D102 same-document replays of a T4 match) | 4,540 |
| T0 mint (no candidate) | 770 |
| T4 match | 3,828 |
| T4 `new` | 594 |
| T3 match | 22 |

Confidence that T4 reported for its 3,828 matches:

| Reported confidence | T4 matches |
| --- | ---: |
| below 0.5 | 206 |
| 0.5 to below 0.7 | 759 |
| 0.7 to below 0.9 | 1,071 |
| 0.9 and above | 1,792 |

Three observations follow.

1. **Most matches are not strongly supported.** 965 matches (25%) were made at
   a reported confidence below 0.7. A typical low-confidence rationale, in
   paraphrase: "nothing distinguishes the mention from either candidate; choose
   the first by relevance order", recorded as a match at confidence 0.42. The
   prompt told the model to do exactly that.
2. **Many matches rest on names alone.** 1,228 T4 matches (32%) were made when
   no supplied candidate had a profile at all: every candidate's T3 gate was
   `profile_missing`. The model saw only names and aliases on the candidate
   side, so the match could only be a name match. D95 exists precisely because
   a shared name is not identity.
3. **D102 amplifies each weak match.** Every one of the 4,540 T0 replays copies
   a T4 match into later mentions of the same document. A wrong first match is
   repeated for the rest of the document.

The registry shows the result. Of 1,364 active entities, 12 carry more than 30
distinct alias spellings and 56 carry 11 to 30. A manual review found entities
that had absorbed clearly different referents. Neutral examples of the shapes
found:

- one entity holding many different numbered items such as "decision 1",
  "decision 11", "decision 12" and "decision 32". Trigram blocking (T1) surfaces
  "decision 12" as a candidate for "decision 13" because the spellings are
  similar; match bias then joins them because nothing in a thin profile
  contradicts it;
- one entity holding both a shared control database and the per-customer
  databases it manages;
- one entity holding a command-line flag, a generic "access token" and an
  error code.

### 4.2 The two error directions are not equally repairable

D100 treated a false merge and a false split as two errors of similar kind. They
are not. Recognition writes a mention directly onto the chosen entity
(`resolution_decisions` plus `mentions`), and facts normalized from that claim
are placed on that entity. A recognition match is **not** a merge event.
`unmerge` reverses merge events only
([`identity_merges.py`](../../src/rememberstack/spine/identity_merges.py) `unmerge` and
`_reverse_event`). A false match therefore cannot be undone by the identity
machinery; it contaminates the entity's profile, which then attracts further
wrong T3/T4 matches.

A false split, by contrast, leaves two entities whose later merge is an
ordinary reversible merge event with a recorded snapshot.

### 4.3 Merge-late is now a real mechanism

D99's convergence could not repair fragments in practice. D166
([design](../designs/periodic_identity_convergence_design.md)) replaces it with
a periodic job that:

- records an entity in a durable needs-identity-check set
  (`identity_check_requests`) whenever the profile refresher publishes a new
  profile for it, including its first profile;
- nominates candidate pairs by similar spelling (the trigram and phonetic
  indexes) and by nearby profile vectors, so similarity only nominates;
- decides each pair with one Jev `Choice` (`same`, `different`,
  `insufficient`, each with a calibrated probability) and keeps a pair
  decision log, so an unchanged pair is never asked twice;
- prevents chaining: a merge needs a direct `same` verdict between the two
  current roots, and each root takes part in at most one merge per pass, so a
  later fragment is judged against the survivor as it now is;
- applies reversible merges automatically when auto-merge is enabled,
  star-shaped (at most one merge per connected component of qualifying pairs
  per run, always into the component's oldest root), except when both roots
  span more than `hub_document_cap` documents (starting 3) or both closures
  already hold more than `max_closure_members` entities (starting 50); under
  the owner's autonomy direction such a guard-refused pair merges only at the
  stricter threshold `guarded_merge_accept` (unset until its own calibration
  passes, so until then it stays separate) instead of being queued for a
  person, and the outcome is recorded in the pair decision log; a
  confident `different` writes a cannot-link; and
- gives the LoCoMo protocol a settle step
  (`remember ops converge-identities --until-settled`) that runs the job to
  completion before any question is answered.

The owner has also decided the direction explicitly: **split early, merge
late**. Recognition creates more entities when unsure, and convergence joins
them later, where the decision sees more evidence and remains reversible.

### 4.4 Generative confidence is not a usable gate; Jev's is designed to be

D100's confidence is an output token stream from a generative model that was
instructed to prefer `match`. It is not calibrated. The fact-adjudication
analysis measured the same problem in another seat: a generative adjudicator
attached a "fun experience" fact to a "won the tournament" fact at confidence
0.98 ([`jev_adjudication_analysis.md`](jev_adjudication_analysis.md) §1.B).
Raising a threshold on such a number does not separate right from wrong
answers.

Jev (TypeSafe System One, D126) answers a typed `Choice` question over a
supplied state and returns the chosen option, its confidence and the full
probability distribution over all options. It is already the default fact
adjudication engine, is reachable through the deployment's OpenRouter key and
zero-data-retention routing, and is metered through the existing
`SystemOnePort`. A threshold on a calibrated probability is a meaningful
policy, and it can be measured on the D22 golden set.

## 5. Alternatives

| # | Alternative | Disposition | Reason |
| --- | --- | --- | --- |
| A | Keep match-biased T4; make D166 stricter | Reject | D166 can only merge. It cannot undo recognition-time matches, which are not merge events. A stricter merge side does nothing about the over-merged entities in §4.1. |
| B | T4 as a Jev `Choice` over the same candidate snapshot, with a calibrated match threshold and an explicit "not sure" option | **Choose** | Calibrated probabilities make a threshold meaningful; one structured call per residue; cheapest per call; same ZDR routing, metering and port as fact adjudication; uncertainty becomes a mint that D166 can repair. |
| C | Keep generative T4, remove the match bias, add a confidence threshold | Reject | The confidence is not calibrated (§4.4), so the threshold would be a folklore constant. It also costs reasoning and output tokens and adds a second provider seat for a classification task. Its one advantage, a free-text rationale, is audit colour rather than authority. |
| D | A per-deployment policy knob (match-biased or conservative) | Reject | LoCoMo would measure one policy while production runs another, and the identity of a stored entity would depend on configuration history. D95 already rejected an identity-policy switch for the same reason. Recognition policy is engine behavior, versioned by the resolver generation. |
| E | Record every recognition match as a reversible merge event (mint per mention, then merge) | Reject | Makes matches undoable but creates one entity row per mention. At millions of documents that multiplies the registry, profile refresh work and merge events by the mention count. |
| F | Restore D99's provisional mint without a working merge side | Reject | That is the measured `conv-26` failure in §3. D167 is acceptable only because D166 exists. |
| G | Hold uncertain mentions unresolved in a pending store until convergence | Reject | Adds a second serving state for facts whose subject is unknown. D100 rejected it; nothing has changed that argument. |
| H | Same-document replay of any earlier decision for the name, including weak D100 matches | Reject | Replaying a weak match spreads its error through the document (§4.1, point 3). |

### 5.1 Jev versus generative T4 in detail

| Property | Generative T4 (D100) | Jev `Choice` T4 (D167) |
| --- | --- | --- |
| Output | `match`/`new`, model-written confidence, rationale | chosen option, confidence, probability for every option |
| Calibration | none; prompt bias shifts confidence | calibrated by design; verified on the D22 golden set before use |
| Threshold meaning | arbitrary | probability that the chosen candidate is right, as measured on labeled pairs |
| Price per call | D102's measured `conv-26` store: $0.251951 for 1,015 paid T4 attempts, about $0.00025 each, with reasoning and output tokens | $0.042 per million input tokens through OpenRouter ([OpenRouter analysis](systemone-via-openrouter-zdr-20261124.md)); a 4,000-token state costs about $0.00017 |
| Latency | one reasoning generation | one structured evaluation with no generated text; to be measured in the qualification run |
| Zero data retention | OpenRouter ZDR chat routing | OpenRouter `typesafe/zdr` endpoint under the same deployment flag; the direct TypeSafe route and the native backup are refused under ZDR (D126) |
| Availability | OpenRouter provider rotation (D127) | single provider; recognition uses the primary Jev client only (D126's `openai_decisions` backup is uncalibrated for the threshold and never answers T4); failures are visible, retried worker failures |
| Model drift | pinned model id | T4 requests a versioned Jev release, never the `jev-latest` alias (§6.4); a release change is a new resolver generation with a new D22 calibration |
| LoCoMo risk | low fragmentation, hidden false merges | more fragments before convergence; bounded by the settle step (§8) |

The deciding property is calibration. A conservative policy needs a gate, and a
gate is only as good as the number it reads.

## 6. The chosen policy

The binding contract lives in the identity design; this is the summary and its
reasoning.

1. **T4 is a Jev `Choice`.** The state is the bounded candidate snapshot that
   T4 already receives: mention name, claim text, and for each candidate its
   canonical name, aliases (at most 20), profile description, salient facts and
   T3 score or gate. The options are one handle per evidence-bearing candidate
   (§6.2), `NEW` and `UNSURE`. A match is committed only when the chosen option
   is a candidate and its probability is at least the versioned threshold
   `t4_match_accept` (starting value 0.90, to be calibrated). Every other result
   mints a new entity. There is no tie rule; when several candidates remain
   compatible, the probability spreads across them, falls below the threshold
   and the resolver mints.
2. **Positive evidence is required for a match.** The instructions say that a
   shared name, generic compatibility or the absence of contradiction is not
   evidence; a match needs specific identifying evidence such as the same role,
   relationship, place, event or distinctive fact. Different numbers, versions,
   codes or identifiers in two names denote different things unless the
   evidence says they are aliases. That last rule is aimed directly at the
   "decision 12" versus "decision 13" shape.
3. **No match on names alone.** A candidate is evidence-bearing when its
   snapshot supplies a non-empty profile description or at least one salient
   fact. If no candidate is evidence-bearing, the resolver mints without
   calling T4. Candidates without evidence still appear in the state so the
   model knows the name is shared, but they are not selectable. This turns the
   1,228 names-only matches in §4.1 into mints and saves their T4 calls.
4. **T3 is unchanged.** One candidate, a current profile vector, cosine at least
   0.88. T3 was already conservative and accounts for only 22 hosted decisions.
5. **Document-local replay replays only confident decisions (D102 amended).**
   The first D167 decision for a name in a document becomes that document's
   anchor when it is a confident match (T3 accept or a T4 match at or above the
   threshold) or a mint. Later exact mentions in the same document reuse it.
   D100-era T4 matches no longer authorize replay. The binding contract rolls
   from `document-t0-v1` to `document-t0-v2` (§7).
6. **Recognition writes no automatic cannot-link.** A recognition-time `NEW`
   is a judgment between a single mention and a few thin profiles. D99 showed
   that such early exclusions block later repair. D166's pair decision log,
   which sees both entities' accumulated evidence, owns pair verdicts.
   Existing exclusion rows keep their current status.
7. **Every mint is ordinary and merge-eligible.** There is no provisional state.
   When the minted entity's first profile is published, D166 records it in its
   needs-identity-check set; D167 adds no hook of its own. Each decision records
   a fixed `recognition_basis` (§6.3) so operators can see how much convergence
   work recognition is creating.

### 6.1 Why mints may anchor a document

D102 deliberately refused to let a mint anchor replay: "a mint ... has not paid
for the requested source-local T4 judgment." Under D167 that refusal becomes
harmful. Picture the first LoCoMo session that mentions Caroline. The first
mention finds no candidate and mints entity A. Her profile is published only
after the session's claims have all been normalized (the claim-normalize
barrier, D88/D90). Until then, every further "Caroline" mention in the session
sees candidate A without a profile, so the names-only rule mints again: one
entity per mention, the D99 failure.

Letting the mint anchor the document means the session produces exactly one
Caroline. The risk is the one D102 already accepted for matches: if one
document really mentions two different people with the same canonical name, a
later mention of the second may be replayed onto the first. A replayed mint
cannot cause a cross-document false merge, because replay never leaves the
document.

### 6.2 Why "not sure" is an option

With only candidates and `NEW`, a model facing thin evidence must spread
probability between "it is A" and "it is someone new", which makes `NEW`
probabilities hard to read. `UNSURE` gives that mass a home. Both `NEW` and
`UNSURE` mint, so the distinction does not change what is written, but it is
cheap audit evidence: a deployment where most T4 calls end in `UNSURE` is
asking D166 to do most of the identity work, and the ratio shows it. This is
not D99's tri-state: D99's third outcome produced a provisional entity with no
working repair; D167's produces an ordinary entity that D166 checks.

### 6.3 Recognition basis vocabulary

Each final decision records one of: `document_replay`, `mint_no_candidates`,
`mint_names_only`, `t3_match`, `t4_match`, `t4_new`, `t4_unsure` (Jev chose
`UNSURE`, or chose a candidate below the threshold). The vocabulary is fixed so
it is safe for metric labels; names and ids stay in the audit features.

### 6.4 Pinning the Jev release

`t4_match_accept` is calibrated against one Jev release, so T4 must not follow
a moving alias. The provider documentation, retrieved 2026-11-30, says:

- TypeSafe's API lists versioned IDs `jev-1.14.0` and `jev-1.13.0` and the
  aliases `jev-latest` and `jev-preview` (both `jev-1.14.0` at retrieval).
  "Versioned IDs such as `jev-1.14.0` are accepted by the `model` field", "an
  alias moves when a new release ships, so its answers can change without any
  change to your code", and "if you have tuned confidence thresholds against
  one version, send that version's ID instead of the alias"
  ([models](https://docs.typesafe.ai/models.md),
  [changelog](https://docs.typesafe.ai/changelog.md)).
- OpenRouter's System One endpoint lists `typesafe/jev-1.13`,
  `typesafe/jev-1.14` and the alias `~typesafe/jev-latest`; bare IDs are
  prefixed (`jev-1.13` is routed as `typesafe/jev-1.13`) and IDs with an author
  prefix are used as-is
  ([TypeSafe SDK guide](https://openrouter.ai/docs/guides/community/typesafe-sdk.md),
  [Jev guide](https://openrouter.ai/docs/guides/community/jev.md)).
- The only dated string, `typesafe/jev-1.13-20260917`, appears in OpenRouter's
  example *response* as the served model. No source says a dated ID can be
  requested.

So no dated ID is requestable, but a **versioned release** is, on both routes.
T4 requests the release named in the resolver configuration
(`resolver_versions.tier_config`), starting with Jev 1.14: `jev-1.14.0` on the
direct TypeSafe route and `typesafe/jev-1.14` on OpenRouter, the documented
form for each route. T4 never sends an alias. D166's identity job pins the
same release (`IdentityConvergenceSettings.jev_release`, default `jev-1.14`)
through the same release-to-wire mapping in `TypeSafeSystemOneClient`, so one
release answers both identity decisions. Recognition keeps its release in the
resolver generation because its threshold is calibrated against it. The shared
`REMEMBERSTACK_TYPESAFE_MODEL` setting continues to govern fact adjudication
only. Every decision records the served model ID from the response (for
example the dated `typesafe/…-YYYYMMDD` form), so a silent provider-side change
within a release is still visible. Moving to another release is a new resolver
generation and needs a new D22 calibration record. The provider pages disagree
on which release is current (OpenRouter's SDK examples use 1.13, its Jev hub
calls 1.14 current), so WP-R.1 confirms that both routes accept the pinned ID
before calibrating.

## 7. Reuse boundaries (Rule 4)

D167 changes no extraction, chunking or embedding input, so none of the
Rule 4 paid-reuse keys change. The boundaries it crosses are:

| Boundary | Changes? | What re-runs on an existing store | Paid work reused |
| --- | --- | --- | --- |
| `RESOLVER_VERSION` | Yes, new generation | Nothing. Existing `resolution_decisions` are append-only and stay in force. Only mentions resolved after the deploy use D167. | Everything. |
| `ResolutionThresholds` (`resolver_versions.thresholds`) | Gains `t4_match_accept` | Nothing; stamped with the new generation. | Everything. |
| `E3_NORMALIZER_VERSION` / `FACT_NORMALIZER_VERSION` | **No** | Nothing. The normalize prompt and output are unchanged. | A reused claim in a later version of a lineage keeps its `claim_id`, and its `normalization_outputs` and `fact_applications` are keyed by `(claim, normalizer generation)`, so it is neither normalized nor recognized again. Only claims from changed chunks are recognized under D167. |
| Fact adjudication generations | No | Nothing. | Everything. |
| `document_binding_generation` | `document-t0-v1` → `document-t0-v2` | A metadata-only migration adds `recorded_contract` (default `document-t0-v1`) to `document_entity_bindings`; setup relabels explicit-decision rows in a bounded pass and sets v2. No row deleted, no provider call. | Everything; the projection is derived data. |
| Chunk, Selection, Claimify, embedding keys | No | Nothing. | Everything. |

Why not bump the normalizer generation, as D100 and D102 did? A normalizer bump
makes the next version of every existing lineage normalize all of its claims
again, including unchanged ones: paid normalization calls, recognition and fact
adjudication for content that did not change. That violates "a new version
costs only its edit" to buy nothing, because unchanged claims would merely be
re-resolved by a policy that existing decisions in other documents do not use
either. D151 changed resolver behavior without a normalizer bump for the same
reason. The benchmark still detects the change through readiness, which
reports `document_binding_generation` and is already pinned by the LoCoMo
protocol (§9).

Why label binding rows with the contract that wrote them? A v1 membership row
records that some entity was used for a name in a document under match bias.
If v1 rows counted toward conflicts, the first D167 decision in a later version
of an existing lineage could add a second row for the same name, replay would
be disabled for that name forever, and every later mention lacking profile
evidence would mint again. Deleting v1 rows would avoid that, but D166's hub
guard counts the distinct documents per entity from these same rows; deleting
them would make long-established hubs look small and let two of them
auto-merge. So rows stay, carry `recorded_contract`, and only `v2` and
`explicit` rows can authorize replay or count as a second anchored row (design
§3.1.2, replay rule 1); a v1 row of another entity stops replay only through
an explicit cannot-link (rule 2). Rows written by
explicit decisions (resolution decisions stored with `decided_by = 'human'`,
which means an explicit decision) are relabelled `explicit`, so an explicitly
recorded split still blocks replay. A merge only redirects the absorbed
entity and moves no mention decision, so an unmerge writes such a decision
only for a snapshot mention whose live decision now names a different entity
(a later decision moved it); where the mention's decision still names the
absorbed entity, or forget erased the snapshot, it writes none, and the
explicit cannot-link between the two entities blocks replay instead (design
§3.1.2, replay rule 2).

**One-time cost on existing lineages.** After the rebuild, the first mention of
each name in the changed content of an existing lineage pays a full
recognition (T3, a Jev call or a free mint) instead of a v1 replay. The cost is
bounded by the number of distinct names in changed chunks and happens once per
document and name.

**Existing over-merged entities are not repaired by D167.** No existing decision
is re-run. The repair path for an existing deployment whose entities absorbed
different referents at recognition time is fresh re-ingestion of its sources
into a new deployment on D167 code, followed by D166 convergence. It re-pays
extraction and is a deliberate operation, never an automatic side effect of
upgrading. D167 designs no mention-level re-recognition machinery: one known
deployment needs the repair, and re-ingestion already provides it.

## 8. Effects on entity counts and query-time recall

### 8.1 Entity counts before convergence

Recognition now creates more entities. The worst case is bounded: with mint
anchors, recognition creates at most one entity per (document, exact canonical
name) beyond what match bias would create, except in documents whose binding
already holds two entities for that name (§10, failure 4).

On the hosted brain, if the same corpus were ingested again under D167:

- the 1,228 names-only T4 matches would each become a mint, adding up to 1,228
  entities (about 90% more than today's 1,364 active entities);
- an unknown share of the remaining 2,600 profile-backed T4 matches would fall
  below the Jev threshold and also mint. Generative confidence cannot predict
  that share. The upper bound is all 3,828 T4 matches, roughly 5,200 entities
  before convergence; and
- the 4,540 replays would follow their new anchors and add no entities.

These are entities before D166 runs. After convergence the target is one entity
per real referent: the true repeats rejoin, and the over-merged shapes in §4.1
never form.

### 8.2 Query-time recall before the settle step

Between recognition and convergence, one person can exist as several entities.
Effects on reads:

- **Text channels are unaffected.** Claim search, chunk search and fact-text
  search find text regardless of which entity it is attached to.
- **Entity-centric reads see fragments.** `resolve_entity("Nate")` returns
  several ids, explicitly ambiguous as D97 and D99 already require. An agent
  that reads only one id's facts or neighbourhood misses the others.
- **Fact adjudication sees only one fragment's facts.** A new fact about a
  fragment is deduplicated and checked for supersession only against that
  fragment's facts. Two fragments can hold the same proposition twice, or an
  old and a new state without the old one being closed, until they are merged.
  A D166 merge is a redirect: the survivor's reads and profile then include
  both fragments' facts, and evidence that arrives after the merge is placed
  against the whole closure. Facts that the two fragments accumulated before
  the merge are not re-adjudicated against each other, so a duplicate or an
  unclosed older state stays as a parallel fact on the survivor, each with
  correct evidence. This is an accepted residual of the simplified D166.
  Match bias had the mirror-image problem:
  facts about two different things were adjudicated against each other on one
  over-merged entity.

### 8.3 How the settle step bounds it

The window is closed by convergence, not by recognition. A fragment becomes
comparable when its first profile is published, after its document's claims
have all been normalized; in production the window is then D166's period plus
its processing time. D167 adds at most one needs-check entry per mint, through
D166's own profile-publication hook. In LoCoMo, D166's settle step runs the job to
completion before the first question, so every scored answer reads the
post-convergence registry. The qualification run (§9) measures whether that is
enough.

## 9. LoCoMo qualification

### 9.1 Why a new protocol identity is required

The current benchmark protocol is Full-v47
([`benchmarks/locomo/README.md`](../../benchmarks/locomo/README.md)). It cannot
be reused:

1. Full-v47 pins the pre-D163 query-surface manifest. Current `main` serves the
   D163 manifest, so a Full-v47 run fails its surface check before execution.
2. Full-v47 requires readiness to report `document_binding_generation =
   document-t0-v1`. D167 deployments report `document-t0-v2`.
3. D166 adds the settle step and runs with its job and auto-merge enabled, which
   changes the processing contract.
4. No Full-v47 benchmark has been run; the published results reuse Full-v45
   ingestion with Full-v46 answering (README "Published results").

D166 introduces its own protocol identity after Full-v47 together with its
auto-merge flip: the D163 surface, the settle step with auto-merge on and the
identity bindings. That identity is never scored; D166's replay qualification
on retained stores is its gate. D167 then bumps the protocol once more to pin
its recognition bindings, and the qualification run uses that final identity:
the single paid `conv-42` run for both decisions, after D167's implementation
has landed. Because `E3_NORMALIZER_VERSION` does not change, the protocol pins
recognition through readiness: `document_binding_generation =
document-t0-v2`, `resolver_version`, `t4_match_accept` and the
`entity_resolution` binding (the pinned Jev release). D167 does not define a
protocol without the settle step, because recognition without convergence is
not the system being measured.

Ingestion bindings stay the protocol's except recognition, whose T4 is the
pinned Jev release instead of the generative simple-model seat. To compare
with the baseline, answering and both judges use the published run's
settings: `openai/gpt-6-luna-pro` at high reasoning and temperature 0, `k=50`
and `candidate_k=200`, through the explicit comparison controls (the
protocol's default answer model is `openai/gpt-6-luna`).

### 9.2 The run

- A fresh dedicated deployment, conversation `conv-42` only (29 sessions,
  629 turns, 199 scored questions in categories 1–4; the speakers are Joanna
  and Nate).
- Full re-ingestion on the implementation revision of D166 plus D167, with
  D166's job and auto-merge enabled.
- The settle step is `remember ops converge-identities --deployment ID
  --until-settled --max-wait-s <pinned>`. Answering starts only when it
  reports `settled = true`, zero parked requests and `stopped_because = null`;
  "settled" is D166's definition at the pinned protocol. Answering and both
  judges
  (native semantic and Mem0-style) follow.

### 9.3 The comparison

The baseline is the `conv-42` subset of the published 1,540-question result:
the 2026-11-16 re-answer run over retained Full-v45 ingestion (Full-v46
answering). Its external run record gives **182 of 199 correct with the native
judge and 191 of 199 with the Mem0-style judge** for `conv-42`; the repository
records only the ten-conversation totals, and the per-question answers and
grades live in that run's retained artifacts. Because the protocol identities
differ, this is a development comparison, not a new publishable score.

The run **passes** when:

1. it gets at least 182 of 199 correct with the native judge **and** at least
   191 of 199 with the Mem0-style judge (the published headline judge);
2. a per-question diff explains every question that was correct in the baseline
   under either judge and is wrong now under that judge, from its saved tool
   trace. A newly wrong answer caused by
   identity (an unmerged fragment the answer needed, a wrong merge, or a fact
   split across fragments) fails the run even if the total is higher;
3. after settle, Joanna and Nate are each exactly one active entity, no merge
   joins two different people, and D166's pair decision log holds no current
   `guard_refused` outcome (a guard tripped and `p_same` stayed below
   `guarded_merge_accept`) for a pair involving either speaker; `guard_merged`
   pairs are reported, not gated; and
4. the D22 same-name canaries remain zero-false-merge.

The run reports, next to the baseline's ingestion record: active entities
before and after settle, D166 merges applied, guard refusals by kind, the
`recognition_basis` distribution, Jev T4 and identity call counts, latency
(median and 95th percentile), any rate-limit backoff while T4 and the identity
job share one key, and provider spend by tier.

### 9.4 What a regression means

D167 has no switch and no hosted hold: its implementation lands before the
shared D166/D167 qualification run, as the final intended shape. A failed
qualification is therefore a defect in the shipped system. It is fixed forward
by a reviewed change to the design or code (for example the threshold or the
Jev instructions) and a fresh qualification run, never by a hidden fallback to
match bias. D167's implementation still cannot merge before D166's auto-merge
flip (plan, dependency on D166), because without it recognition would only
fragment.

## 10. Failure modes

1. **Convergence not running.** If D166's job is stopped or auto-merge is off,
   fragments persist. The registry grows by at most one entity per document and
   name, the `recognition_basis` counts and D166's needs-check backlog make it
   visible, and turning convergence on repairs it. With auto-merge off nothing
   merges; there is no review queue for a person to work through.
2. **Jev unavailable.** Recognition never mints because Jev is down: a silent
   mint would turn an outage into fragments that look like ordinary
   uncertainty. The resolver lets the System One error propagate, and the
   normalize work item takes the existing dependency-unavailable path of the
   work ledger (`_dependency_unavailable` in `workers/base.py`): the attempt
   fails, is retried after the longer, jittered dependency backoff, and keeps
   its claim and normalization output. Exhausted attempts reach the DLQ and
   remain replayable. Accounting failures stay non-retryable and invalid
   answers retry, as in other stages. Any other failed call is classified with
   D166's `jev_model_unknown`, then `jev_unavailable` (the adapter attaches
   the HTTP status to every error for a response of 400 or above): an unknown
   model (a 404 saying the pinned release does not exist, or a 400 or 404
   saying its id is not valid) is an outage; any other 400, 413 or 422 refusal fails the item
   non-retryably with code `recognition_jev_refused`, visible in the DLQ and
   replayable after a fix; every other status, and no status, is an outage.
   A refusal is not turned into a mint, because a refusal that is really
   deployment-wide (a question-schema defect, say) would otherwise degrade
   every ambiguous mention silently. A
   retried attempt does not recognize the claim's already-committed references
   again, because their mention ids are deterministic (design §3.3.4); without
   that, a retry in a same-name conflict document could mint a duplicate.
   Recognition uses the primary Jev client only: D126's opt-in
   `openai_decisions` availability backup serves a different model whose
   probabilities were never calibrated against `t4_match_accept`, so it never
   answers T4 (as in D166 §7.3).
3. **Calibration drift.** The threshold means something only for the Jev
   release it was calibrated on. T4 therefore requests a versioned release
   (§6.4), and every decision records the served model ID returned by the
   provider. A served ID that differs from the calibration record is visible in
   telemetry; changing the requested release is a new resolver generation with
   a new calibration.
4. **Same-name conflict inside one document.** When a document already binds two
   entities to one exact name (two people called Jan, or an explicitly recorded split), replay
   is disabled for that name in that document, and each later mention without
   profile evidence mints. Fragments are bounded by that name's mentions in that
   document and are merged by D166 once profiles exist. This is the honest
   outcome: recognition cannot tell the two apart without evidence.
5. **A wrong first decision is replayed.** The D102 trade remains, but it now
   applies only to confident matches and mints. A replayed mint can only
   under-merge across documents.
6. **Facts split across fragments.** Duplicate or unsuperseded facts exist
   across fragments, and after their merge they stay as parallel facts on the
   survivor; only later evidence is placed against the whole closure (§8.2).
7. **Profile quality of small fragments.** A fragment with one or two claims has
   a thin profile, which makes D166's nomination and Jev decision harder. The
   settle step and the conv-42 identity gate measure whether that matters.
   A fragment that never gains a fact has no profile and is never compared by
   D166; it holds only mentions and remains a visible, ambiguous candidate for
   `resolve_entity`.
8. **More background work.** Each fragment gets its own profile refresh and
   embedding, and each merge refreshes the survivor's profile. These are
   embedding calls proportional to the number of mints, not to the corpus.
9. **D166's guards blocking protagonist fragments.** A session fragment of a
   LoCoMo speaker can carry more than 100 mentions, because document-local
   replay attaches the whole session to it, and a widely mentioned tool can
   leave more than 50 fragments. Guards measured by mention count or by
   merged closure size would refuse these merges, leaving the speaker in
   pieces. A guard that counts documents is not enough on its
   own either: if disjoint fragment pairs merged in parallel, eight
   single-document fragments of one speaker would form four two-document roots,
   then two four-document roots, and the last merge would be refused because
   both sides exceed the cap.

   Settled with D166
   ([§8.2](../designs/periodic_identity_convergence_design.md#82-merges-direct-one-step-at-a-time-guarded)):
   - the hub guard counts distinct documents per root and refuses only when
     *both* roots exceed `hub_document_cap` (starting 3); the closure guard
     refuses only when *both* closures already exceed `max_closure_members`
     (starting 50);
   - absorption is **star-shaped**: a run groups its qualifying `same` pairs
     into connected components and applies at most one merge per component,
     always into the component's anchor (its oldest root), choosing the
     anchor's pair with the highest `p_same`. Only the anchor grows, so the
     absorbed side is a fragment as recognition left it (one document under
     D167), and neither guard can refuse it. A component of *n* fragments
     settles in *n − 1* runs, which the settle step runs back to back;
   - if the guards refuse every qualifying pair of an anchor (one of the
     residual cases below), those pairs are evaluated at D166's stricter
     threshold, and every pair that still does not merge is recorded with its
     entity ids in the pair decision log; the anchor
     and its pairs are set aside, and the star rule runs again on each
     remaining component with that component's oldest root as anchor. For
     example, in {A, B, C} with A oldest, (A, B) refused and (B, C)
     qualifying, C merges into B in the same run. Every run therefore either
     merges in each component or records its remaining pairs as refused; no
     component stalls.

   The residual is accepted by design and falls to the stricter bar:
   recognition already
   joined one fragment's mentions from more than `hub_document_cap` documents,
   or two parts of one referent grew as separate components past the cap
   before any document linked them. The qualification requires zero
   `hub_guard` and `closure_guard` refusals for the `conv-42` speakers.

## 11. Cost model at scale

Recognition stays bounded per mention: one bounded candidate query, at most one
embedding for T3, and at most one Jev call. Names-only cases and replays make no
provider call. Compared with D100, recognition makes fewer paid calls (names-only
mints are free and mint anchors cover more repeats), and each call is cheaper
(§5.1). On the hosted brain's 4,422 T4 decisions in force, recognition spend is
well under one US dollar under either engine; it was never the cost that
mattered.

The cost that moves is convergence. Every extra mint becomes one needs-check
entry, one profile refresh, and the pair decisions D166's nominator generates
for it. All of these are proportional to the number of mints created by new
content. D167 introduces no sweep over the deployment and re-runs nothing on
existing content. The only one-time work is the bounded relabelling of
explicit-decision binding rows (§7).

## 12. Questions resolved before acceptance (2026-11-30)

The first draft left six questions open. The supervisor resolved them following
the owner's direction:

1. **Repairing existing stores:** fresh re-ingestion into a new deployment.
   No re-recognition machinery is designed (§7).
2. **Facts when fragments merge:** first resolved as merge-triggered
   consolidation in D166; the owner's later simplification of D166 removed it,
   so facts accumulated before a merge stay as parallel facts on the survivor
   (§8.2).
3. **Jev as a required dependency:** accepted. Jev is already the default fact
   engine and an OpenRouter key is enough. An outage never mints; it takes the
   work ledger's dependency-unavailable retry path (§10, failure 2).
4. **Pinning:** no dated ID is requestable, so T4 pins a versioned Jev release
   and records the served model ID in every decision (§6.4).
5. **Starting threshold:** 0.90, a starting point until the D22 calibration.
6. **Hub and closure guards:** agreed with D166 so that single-document
   fragments of one referent can always auto-merge into the protagonist
   (§10, failure 9).

**Alignment with D166 (2026-12-02/03).** After D166 slice 1 and its
autonomous-identity amendment merged, the supervisor aligned D167 with them
and with the owner's autonomy direction:

1. **Order.** The recognition cut (WP-R.2/R.3) lands after D166's calibration
   harness and its auto-merge flip.
2. **Two protocol identities, one paid run.** D166's identity (settle step,
   identity bindings, auto-merge on) lands with its flip and is never scored.
   D167 bumps the protocol once more for its recognition bindings, and the
   single paid `conv-42` run happens on that final identity (§9.1).
3. **Settled means settled.** `--until-settled` must report `settled = true`,
   zero parked requests and `stopped_because = null` under a pinned
   `--max-wait-s`, by D166's definition at the pinned protocol (§9.2).
4. **No review queue.** D166 decides guard-refused pairs at
   `guarded_merge_accept` (unset until its guarded-stratum calibration passes,
   so they stay separate) and records the outcome in the pair decision log;
   D167's speaker gate uses D166 §8.3's current-guard-refusals query (§9.3).
5. **Explicit decisions.** D166 redefines the stored actor and cannot-link
   basis value `human` as "an explicit decision"; the stored value is not
   renamed (an in-place enum
   rename is unsafe for the previous release, D160). D167 keeps its own binding
   contract value `recorded_contract = 'explicit'` and filters explicit
   decisions with `decided_by = 'human'` (index `ix_resdec_explicit`).
6. **One pinned Jev release** (`jev-1.14`) for both decisions, mapped by
   `TypeSafeSystemOneClient.wire_model_id`.
7. **Profile build.** A missing or unsafe System One route refuses the
   self-host profile at build (D166 defines the refusal; recognition relies on
   it).
8. **Outage versus refusal.** Recognition uses D166's `jev_model_unknown` and
   `jev_unavailable` rules, in that order, after separating accounting
   failures (non-retryable) and invalid answers (retryable): an unknown model
   or any other outage takes dependency backoff, and any other 400, 413 or 422
   refusal fails the item non-retryably and visibly. No failure mints.
9. **Calibration reuse.** WP-R.1 reuses D166's labelled fixture format and
   Wilson-bound harness, and sizes its set for a 0.97 bound (at least 150
   `same` cases).
10. **No hosted holds.** The owner lifted hosted gates ("ship it in the final
    intended shape"): D167 has no kill switch or hosted hold, and a failed
    qualification is a defect fixed forward, not a reason to switch back to
    match bias.

**Post-merge review fixes (2026-12-03).** A GPT-6.2 sol review of the merged
alignment found six majors, fixed in the designs, with the owner's simplicity
direction (D166 is simplified at the same time: no merge fact consolidation,
no `principal_id`, `keep_apart` refuses on already-merged entities):

1. **Replay respects explicit splits.** An unmerge that writes no snapshot
   decision in a document (the mentions there were still decided to the
   absorbed entity) leaves the restored entity's binding row at v1, so it is not counted; replay
   now also refuses when an effective explicit cannot-link separates the
   anchored entity's closure from the closure of another entity bound to the
   same document and lemma, whatever that row's contract. Closures, not the
   two ids, are compared, because an explicit link made before one side was
   absorbed still binds its whole closure (D166's nomination rule).
2. **No publisher shortcut.** A recognition attempt that published the
   normalization can stall past its lease while a requeued attempt resolves
   the same reference, so every attempt looks up the committed decision under
   the lemma lock before any provider-free commit.
3. and 4. **Quiescent cutover instead of compatibility machinery.** Producers
   stop, the previous release drains the whole work ledger, and its
   dead-lettered normalize items are replayed on it until none remain; only
   then do its processes stop and the migration run. Replaying an old
   dead-lettered claim under D167 instead was rejected: D167 cannot see the
   old attempt's randomly identified decisions, so it could mint a new entity
   beside a fact application that already names the old one. No rollback
   after the cutover; no compatibility release or fencing.
5. **Rebuilds use live testimony.** The explicit pass, its verifier and the
   full repair use the live-lineage rebuild's carriage predicate and write
   each document under its lineage lock after re-checking it. The full repair
   is the live-lineage rebuild run for every document, so it replaces rows
   (removing stale anchors) and shares the alias expansion of coordinate-less
   explicit decisions.
6. **T4 calibrated on T4 alone.** `t4_match_accept` and its Wilson bound use
   only cases that reach T4 and committed T4 matches; the `same`, hard
   `different` and multi-candidate quotas count only T4-reaching cases, so
   the threshold always meets plausible wrong candidates; the whole cascade
   keeps its pooled precision floor and canary checks.

A second review round tightened four details without new machinery: an anchor
authorizes replay only while a live version still carries its claim (a
decision that commits just after a version removal cannot anchor later
replays); both lemma-locked transactions read at `READ COMMITTED` after the
lock is granted, so a waiting retry sees the winner's decision; an unknown Jev
model is an outage, as in D166, not a refusal; and coordinate-less explicit
decisions are expanded by both rebuilds and the explicit pass, never by the
trigger. A third round made version removal replace the document's binding
rows from surviving testimony in its own transaction instead of only clearing
them, so no window exists in which a cleared conflict row lets a new anchor
replay a second same-name entity. A decision that commits just after a removal
withdrew its claim still writes a membership row; it can only make D166's hub
guard refuse a merge it should allow, never cause a wrong one, and it clears on
the next rebuild. That is a stated residual.
