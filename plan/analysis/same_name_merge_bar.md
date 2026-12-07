# Same-name pairs: their own merge bar, no hub guard, and one order to refuse

**Status:** analysis (non-binding). Binding contract:
[periodic identity convergence §7.2](../designs/periodic_identity_convergence_design.md#72-question),
[§8.1](../designs/periodic_identity_convergence_design.md#81-outcomes) and
[§8.2](../designs/periodic_identity_convergence_design.md#82-merges-direct-one-step-at-a-time-guarded).
**Decision:** [D172](../../decisions.md#d172-same-name-pairs-their-own-merge-bar-no-hub-guard-one-order-to-refuse).
**Date:** 2026-12-08.

## 1. What the merge job is for, and what it did

D167 (conservative recognition) creates a new entity whenever it is not sure
that a mention is an existing one. D166's periodic job (`converge_identities`)
is meant to join those duplicates later: it nominates pairs of entities, asks
Jev whether the two are `same`, `different` or `insufficient`, and merges a
pair judged `same` with enough probability.

Release 0.22.24 was measured on two stores on 2026-12-07. Both ran the shipped
settings: both record orders asked for every pair, one merge bar of 0.80 on the
lower `p_same` of the two orders, a hub guard that refuses a merge when both
entities are mentioned in more than three documents.

**Store A: LoCoMo `conv-42`** (public benchmark data, 29 session documents,
the speakers are Joanna and Nate), after the job reported `settled`:

- 283 active entities; the release before D167 had 176. The two speakers were
  37 and 19 active entities instead of one each. Most of them were created by
  the same-document failure that
  [D171](one_entity_per_document_and_name.md) fixes; this analysis is about
  why the merge job did not join them afterwards.
- 827 verdicts between two entities of the same name said `same` and were
  still in force. Their median `p_same` was 0.65 and 1 % reached 0.80. No pair
  of one speaker's entities was ever judged `different`.
- The hub guard refused all 5 same-name pairs that did reach 0.80 (`p_same`
  0.83 to 0.86). All 5 were pairs of one speaker's entities.
- The question tool returned 37 or 19 entities for a speaker on 181 of 199
  questions. The run scored 173 of 199 with the native judge (182 before) and
  186 with the Mem0-style judge (191 before).

**Store B: a private store of 85 design and operations documents.** Only
counts are published.

- 7,455 active entities. The job had not settled when the model provider's
  credits ran out: 2,327 entities were never checked, and 89 merges had been
  applied.
- When recognition was shown an existing entity with exactly the mention's
  name, it joined it 336 times and created a new entity 1,232 times (79 %).
  That is D167 working as designed. The result: 670 names are shared by 2,010
  entities, so about 1,340 entities (18 % of all) duplicate a name.
- The job stored 22,898 pair verdicts. 1,450 are same-name pairs: 1,311
  `same`, 111 `insufficient`, 28 `different`. Of the 1,311, 52 had merged, 578
  had no outcome yet, and 681 (52 %) were below the bar. Most of the 578
  cleared 0.80 and were waiting for the merge phase when the run stopped, so
  roughly 45 % of same-name `same` verdicts cleared 0.80 on this store, and
  about half did not.
- 21,448 verdicts are pairs of different names: 18,292 `different`, 2,229
  `insufficient`, 927 `same`, 37 merged. 20,412 of all 22,898 pairs (89 %)
  were nominated by spelling alone.
- The identity checks were 47,853 provider calls (2.15 USD) of the ingestion's
  106,876 (7.61 USD). The release before made 9,709 identity calls. Identity
  checks are now the largest group of calls.

So the job leaves a large share of the duplicates in place, and most of what
it spends cannot lead to a merge. Three rules cause this. Sections 2 to 4 take
them one at a time.

## 2. One merge bar for two different questions

The job compares two kinds of pair. In a **same-name pair** the two entities
have the same canonical name; the question is whether one name was split. In
every other pair the names differ and the question is whether two names are
one thing. The answers behave differently.

**A labelled sample from store B.** 112 pairs that Jev judged `same` were drawn
14 per cell and labelled SAME, DIFFERENT or UNCLEAR from names and profiles by
a separate labeller. `p_same` is the lower of the two orders.

| Kind | `p_same` | Rows | SAME | DIFFERENT | UNCLEAR |
|---|---|---:|---:|---:|---:|
| same name | below 0.60 | 14 | 8 | 1 | 5 |
| same name | 0.60 to 0.70 | 14 | 11 | 0 | 3 |
| same name | 0.70 to 0.80 | 14 | 12 | 0 | 2 |
| same name | 0.80 and above | 14 | 12 | 0 | 2 |
| other name | below 0.60 | 14 | 3 | 7 | 4 |
| other name | 0.60 to 0.70 | 14 | 6 | 4 | 4 |
| other name | 0.70 to 0.80 | 14 | 11 | 3 | 0 |
| other name | 0.80 and above | 14 | 12 | 1 | 1 |

- Same name at or above 0.60: 35 SAME, 0 DIFFERENT, 7 UNCLEAR of 42. The one
  wrong same-name row is below 0.60.
- Other name: 15 DIFFERENT in all, and still 3 of 14 between 0.70 and 0.80.
  They are a whole and a part of it, a thing and the document or decision
  about it, a thing and a related but distinct item, a concept and the table
  that stores it, a package and one release of it.
- Same-name rows by type of name: a distinctive name, 30 of 30 SAME; a
  numbered item, 12 rows with 7 SAME, 1 DIFFERENT and 4 UNCLEAR (numbers are
  reused across separate logs); a generic word or short acronym, 14 rows with
  6 SAME and 8 UNCLEAR.
- Limits of the sample: each cell has 14 rows, so read it as plus or minus one
  or two. 34 rows share an entity with another row. 49 rows have a profile
  under 60 characters, and those hold 18 of the 21 UNCLEAR: the labeller could
  not tell, which is not evidence of a wrong merge. 13 of the 28 rows in the
  lowest band are below 0.50.

**The public calibration fixture** (`benchmarks/d166_calibration`, the answers
recorded on 2026-12-03, replayed with no call). A pair counts as same-name
when the first name of `entity_a` and of `entity_b` in its state is equal
after the resolver's normalization. 158 of the 878 labelled pairs are
same-name: 96 labelled `same` and 62 labelled `different`. The 62 are
constructed hard negatives, two different things that share a name.

| Pairs | Bar | Both orders `same` at or above the bar | Correct | Labelled `different` among them |
|---|---:|---:|---:|---:|
| same name | 0.80 | 57 | 57 | 0 |
| same name | 0.60 | 75 | 75 | 0 |
| same name | 0.34 | 83 | 83 | 0 |
| other name | 0.80 | 159 | 159 | 0 |
| other name | 0.60 | 247 | 247 | 0 |

None of the 62 same-name hard negatives was judged `same` in either order;
their highest `p_same` in any order is 0.09. Jev's own instructions name this
case under `different` ("two people who share a name but differ in role,
family or place", "two distinct numbered items"). The fixture also shows no
wrong other-name merge at 0.60, which the store B sample contradicts: the
fixture is built from LoCoMo conversations and constructed pairs, and the
calibration record already says its precision is optimistic. That is why the
bar for other names stays where it is.

**Replay of `conv-42`'s stored verdicts.** One bar is applied to every pair,
using the lowest `p_same` in force for the pair, and entities joined by a
qualifying pair are counted once. This understates merging, because most pairs
were never compared and a merge makes the job ask again with a richer profile.

| Bar | Joanna entities | Nate entities | Joins of different names |
|---:|---:|---:|---|
| 0.80 | 37 | 19 | 0 |
| 0.75 | 32 | 16 | 0 |
| 0.70 | 29 | 11 | 0 |
| 0.65 | 25 | 8 | 0 |
| 0.60 | 18 | 7 | 1: a dish and a slice of it, at 0.61 |
| 0.50 | 15 | 7 | 3: the one above; two hiking-trail names at 0.59; a speaker and "turtles" at 0.54 |

Applied to same-name pairs only, no bar in the table joins different names.
14 of the 37 Joanna entities and 6 of the 19 Nate entities have no stored
verdict against any entity of the same name, so no bar can join them in this
replay (§7 explains why). Among the entities that were compared, 0.60 leaves
the 23 Joanna entities in 4 groups and the 13 Nate entities in 1.

**Why 0.60.** The sample has no wrong same-name row at or above it and one
below it, and below it the unclear rows are more than a third. On `conv-42`
most of the gain is reached by 0.60. 0.60 is also above 0.34, the lowest value
the 2026-12-03 calibration record passed, which is the floor the design sets
for any merge default
([§11 item 5](../designs/periodic_identity_convergence_design.md#11-calibration-d22)).
The evidence does not show that it is the best value: 35 clean rows give a
Wilson 95 % lower bound of about 0.90, and the fixture's 75 clean pairs give
0.95, both under the 0.97 the calibration procedure asks of a cutoff. It is a
starting value above the passing cutoff, chosen from live data, as 0.80 was.

## 3. The hub guard refuses the pairs recognition creates

The hub guard refuses a merge when both entities are mentioned in more than
`hub_document_cap` (3) documents. It was added so that two established
entities are never fused on one ordinary verdict.

The design expected the guard not to matter for D167's duplicates: under the
star rule the oldest entity of a group absorbs one small fragment at a time,
and a fragment was assumed to span one document. That assumption does not
hold. Recognition joins an existing same-name entity in 21 % of the cases
where it is shown one (store B), so a fragment collects mentions from several
documents before the job reaches it. A name that appears in 29 documents then
has several fragments above the cap, and no pair of them can ever merge: every
later check finds the same two hubs. On `conv-42` this is what happened to all
5 same-name pairs that cleared the bar.

What the guard protects against in a same-name pair is two different things
with one name, each mentioned in more than three documents, that Jev judges
`same` in both orders. An entity mentioned in four or more documents has a
fuller profile than a one-document fragment, so this is where Jev has the most
to go on. The fixture's guarded stratum holds 31 same-name pairs that the hub
guard would refuse, 20 labelled `same` and 11 labelled `different` (two
established records sharing a name): at 0.60, 19 are judged `same` in both
orders, all 19 correct, and none of the 11.

For same-name pairs the guard therefore blocks the merges the job exists for
and has not been seen to stop a wrong one. For pairs of different names
nothing was measured (no guard refusal is among store B's recorded outcomes),
and the sample shows wrong `same` verdicts there even above 0.80, so the guard
stays for them.

The closure guard (both closures above `max_closure_members`, 50) is a
different check and stays for every pair. Two groups of more than 50 entities
under one name is the shape a generic word produces ("generic word or short
acronym" is the class with the most unclear rows), and it cannot arise for a
name in about 30 documents (§6).

## 4. Most calls cannot change anything

Every pair was asked twice, once in each record order, because the calibration
record measured that swapping the two records changes 6.95 % of outcomes. The
two answers are combined conservatively: the choice both orders made, else
`insufficient`, with the lower `p_same` and `p_different`.

The second answer matters only for a merge. A pair merges only when both
orders choose `same`, so once the first order has chosen `different` or
`insufficient`, no second answer can produce a merge. What the second answer
could still change for such a pair is whether a cannot-link is written: a
first `different` at or above `different_threshold` becomes a `pair_different`
link only if the second order agrees.

That link has one effect. While both profiles are unchanged, the pair is not
nominated, so it does not take one of an entity's candidate slots
([§5 step 3](../designs/periodic_identity_convergence_design.md#5-nomination)).
A pair with a stored verdict is not asked again anyway while both profiles are
unchanged, a link never blocks an explicit merge, and it stops standing as
soon as either profile changes. A wrong link and a missing link both leave
the pair split, exactly as `no_action` does.

**The rule.** Ask the first order. Ask the second order only when the first
chose `same`. Merges are then decided exactly as before, for every pair: the
same two answers, combined the same way. A first answer of `different` or
`insufficient` is the pair's verdict.

**Measured on the public fixture** (878 labelled pairs, both orders recorded):

| | Both orders for every pair | Second order only after `same` |
|---|---:|---:|
| Calls | 1,756 | 1,254 |
| Merge-worthy pairs (0.60 for same names, 0.80 otherwise) | 234 | 234, the same pairs |
| `pair_different` links at 0.90 | 346 | 366 |
| Links on a pair labelled `same` | 1 | 1, the same pair |

The 20 added links are all on pairs labelled `different`. The link precision
on the fixture is 365 of 366, a Wilson 95 % lower bound of 0.985, above the
0.95 the calibration procedure requires of `different_threshold`. 47 % of the
fixture's pairs are labelled `same`, far more than in a live store, so the
fixture understates the saving.

**On the two stores.** Only the combined verdict was stored, so the number of
first-order `same` answers has bounds, not a value: at least the pairs that
ended `same`, at most those plus the pairs that ended `insufficient`.

| Store | Pairs | Ended `same` | Ended `insufficient` | Calls with both orders | Calls under the rule | Saved |
|---|---:|---:|---:|---:|---:|---:|
| B | 22,898 | 2,238 | 2,340 | 45,796 | 25,136 to 27,476 | 40 % to 45 % |
| `conv-42` | 1,696 | 1,490 | 100 | 3,392 | 3,186 to 3,286 | 3 % to 6 % |

`conv-42` saves little because 88 % of its stored verdicts are `same`: they
are the speakers' fragments. On store B, where 94 % of the checks are pairs of
different names and 80 % end `different`, the rule removes close to half of
the identity calls.

**Why "chose `same`" and not "can still reach the pair's bar".** A stricter
rule would skip the second order whenever the first `p_same` is already below
the pair's merge bar. It would save a little more: on store B, 1,433 pairs
(6 %) ended `same` without being merge-worthy, and it could spare the second
call for some of them. It would also make what is asked depend on the bars. A verdict stored
from one order would then be incomplete whenever a bar is lowered later, and
the job would have to detect that and ask again. With the chosen rule every
stored `same` rests on both orders, so a bar can be changed and replayed on
stored verdicts without a call, which is how this analysis was done.

**Asking again.** Nothing is asked again because of this change. The state
shown to Jev and its fingerprint are unchanged, so every stored verdict stays
usable. A stored two-order `same` is what the rule would produce. A stored
two-order `different` or `insufficient` is at least as cautious as the first
answer alone.

## 5. Nomination is left as it is

89 % of the checks on store B were nominated by spelling alone, and pairs of
different names took 21,448 checks for 37 merges. That suggests spelling
nomination of different names is mostly waste. But the store did not record
which nominations led to a `same` or a merge, and it can no longer be asked.
A cut made without that number could remove real merges: of the 32 other-name
rows the labeller marked SAME, 21 differ only by plural, case, hyphen,
spacing, word order or an added generic noun, which is what spelling
nomination finds.

The code offers one cut that cannot lose a merge, and it is the rule of §4: a
pair whose first answer is not `same` cannot merge, so its second call is
dropped. It applies to every nomination source and removes about half the
cost of the pairs that end `different`.

**What the next run must count**, from columns the store already has
(`identity_pair_verdicts.nominated_by`, `choice`, `p_same`, `outcome`, and the
two entities' names):

1. Verdicts, `same` verdicts and merges by nomination source (spelling only,
   vector only, both), split into same-name and other-name pairs.
2. For other-name pairs nominated by spelling alone, the same three numbers by
   band of spelling similarity. The similarity is not stored; it is computed
   when counting, from the two entities' alias spellings.
3. Hub-guard refusals of other-name pairs, with a labelled sample of them.
4. For each name shared by several entities after settling: how many entities
   have a published profile, how many of their pairs have a verdict, and how
   many groups remain.

Item 1 or 2 showing a band with no `same` verdict in a few thousand checks
would justify cutting that band. Item 3 decides whether the hub guard is worth
keeping for different names. Item 4 measures the limits in §6 and §7.

## 6. Can one name in about 30 documents converge?

Take a name that appears in 30 documents. After D171, recognition creates at
most one entity per document for it, so at most 30 entities carry the name;
several of them span more than three documents. Each rule that could keep them
apart:

| Rule | Effect on this name |
|---|---|
| Merge bar | A fragment merges when Jev says `same` in both orders with the lower `p_same` at or above 0.60, against the profile the oldest entity has at that time. This is the model's judgement, not a cap. |
| Hub guard | Not applied to same-name pairs. |
| Closure guard | Refuses only when both closures hold more than 50 entities, which takes at least 102 entities under one name. 30 documents give at most 30. Even the faulty release's worst case, 87 entities created for one name, is below 102. |
| Star rule | One merge per group per run, always into the oldest entity. 30 entities take at most 29 runs. This costs time only: `conv-42`'s settle made 30 runs in 7 min 16 s. |
| Candidates per check | An entity's check compares it with at most `name_candidates` (10) entities found by spelling, exact matches first. See below. |
| Batch, budget, backoff | Time only; a failed call is retried and never becomes a refusal to merge. |
| Entities without a profile | Never compared (§7). |

**The candidate limit.** With more than 11 entities under one name, a check
does not compare an entity with all the others. It compares it with the ten
that sort first: equal spellings rank equally and ties are broken by entity
id, which is random. This cannot stop the oldest entity from absorbing the
rest as long as one of its ten candidates qualifies. Each merge removes a
candidate and the next entity takes its place, and after each merge the
survivor is checked again and asks about its ten candidates with its richer
profile. Entities that wait on a qualifying pair are also checked again each
run. The limit starts to matter only when more than ten entities of the name
remain that the oldest entity cannot absorb: from then on its ten slots are
taken by them, and a further entity that would qualify is not compared with
it again until its own profile changes. In that state the name has already
failed to converge by the model's judgement on more than ten of its entities.

Changing the limit, or the order of equal spellings, was considered and left
out: there is no measurement of how often that state occurs, and item 4 of §5
is the number that would show it.

## 7. What stays split

- **Entities without a published profile.** The job compares only entities
  that have a profile, and an entity has one only when at least one fact about
  it survived
  ([design §14](../designs/periodic_identity_convergence_design.md#14-non-goals-and-documented-boundaries)).
  On `conv-42`, 14 of the 37 Joanna entities and 6 of the 19 Nate entities
  have no stored verdict against any entity of the same name, although the job
  had settled. An entity with a profile is checked at least once and is then
  compared with same-name entities, so these are most likely entities whose
  mentions produced no fact; the retained extract cannot confirm it. The
  same-document failure D171 removes created most of the speakers' entities
  (87 and 47 for the two names, up to 14 for one name in one document), so
  most of these are probably its product. D172 does not change this boundary.
- **Same-name pairs below 0.60 or judged `insufficient`.** They wait until a
  profile changes. In the `conv-42` replay this leaves several groups of Joanna
  entities; a live run asks again after each merge, so the replay is a floor
  for merging, not a forecast.
- **Pairs of different names.** Their bar, their hub guard and their
  nomination are unchanged.
- **The identity question.** For a same-name pair Jev puts almost all the
  probability that is not on `same` on `insufficient`: the 1,487 same-name
  `same` verdicts stored for `conv-42` average 0.01 on `different` and 0.28 on
  `insufficient`. The question describes `insufficient` as "the records are
  related or share a name, but the evidence does not establish whether they
  are one referent or two", which fits any same-name pair with a thin profile.
  So a `p_same` near 0.65 expresses caution, not doubt between two referents,
  and that is what the lower bar relies on. Rewording the question so that it
  separates better is the follow-up already planned in the
  [delivery order](../plans/periodic_identity_convergence.md#follow-up-after-the-flip-identity-question-rework-and-recalibration);
  it needs a paid calibration run and is not part of D172.

## 8. Alternatives considered

| Alternative | Why not |
|---|---|
| Lower `merge_threshold` to 0.60 for every pair | The sample has 7 wrong other-name rows of 28 between 0.60 and 0.80, and the `conv-42` replay joins a dish with a slice of it at 0.61. |
| Use `guarded_merge_accept` as the lower bar | It is read only for a pair that already reached `merge_threshold` and that a guard refused. It cannot lower a bar. Set to 0.80 it would switch off both guards for every pair, including two established entities of different names. |
| Keep the hub guard for same-name pairs and raise `hub_document_cap` | Any cap is reached by a name that appears in more documents than the cap, and then two fragments above it can never merge. |
| Keep the hub guard for same-name pairs above a higher bar | It needs a calibrated bar for guarded pairs, which the record could not set (no real guarded `same` pair), and it would again leave a 29-document name split below that bar. |
| Count a pair as same-name when the two closures share any alias | An alias is recorded whenever recognition matched a mention to an entity, so a shared alias is weaker evidence than a shared canonical name, and it is not what the sample measured. |
| A different bar by type of name (distinctive, numbered, generic) | It needs a classifier for names. The sample is too small to set three bars, and its only wrong same-name row is below 0.60 in any case. |
| Skip the second order whenever the first cannot reach the pair's bar | Saves a little more and makes stored verdicts depend on the bars (§4). |
| Require both orders for a cannot-link as before | It keeps the second call for every pair that ends `different`, which is most of the cost, to protect a link whose only effect is a free candidate slot. |
| Cut spelling nomination of different names | No yield data (§5). |
| Compare every same-name entity with every other, outside the candidate limit | Quadratic in the entities of a name, and not shown to be needed (§6). |
| Merge same-name entities that have no profile | That is joining by name alone, which D167 removed because it produced the over-merged entities of the earlier release. |

## 9. What changes for a store, and what re-runs

- One new setting, `same_name_merge_threshold` (0.60). It joins the
  convergence generation, and `IDENTITY_CONVERGENCE_VERSION` moves to
  `identity-convergence-2026.12b` because outcome rules changed.
- A new generation makes setup queue every entity that has a profile once.
  Their stored verdicts are applied again under the new rules **without a
  provider call**: a same-name `same` between 0.60 and 0.80 and a same-name
  pair the hub guard had refused now merge. Each merge changes the survivor's
  profile, and its pairs are then asked again as after any merge.
- No table, column, index or migration. `orders_asked` already allows 1 and 2.
  The verdict key, the state fingerprint, the question and the pinned Jev
  release are unchanged.
- No extraction, chunking, embedding, normalizer or resolver identity changes
  (CLAUDE.md Rule 4): nothing is re-extracted or re-embedded except the
  survivor profile every merge already refreshes.
- The LoCoMo protocol stays `RS-LoCoMo-Full-v49` and pins the new threshold
  ([LoCoMo §8.2](../designs/locomo_benchmark_design.md#82-d167-recognition-qualification)).
  It is the second pin the first `conv-42` ingestion proved wrong, corrected
  under the exception D171 states there: no Full-v49 result is published, and
  an artifact is identified by the name together with its protocol
  fingerprint, which hashes the identity environment and bindings.
