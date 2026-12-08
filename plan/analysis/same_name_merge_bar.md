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

Release 0.22.24 was measured on two stores. Both ran the shipped
settings: both record orders asked for every pair, one merge bar of 0.80 on the
lower `p_same` of the two orders, a hub guard that refuses a merge when both
entities are mentioned in more than three documents.

**Store A: LoCoMo `conv-42`** (public benchmark data, 29 session documents,
the speakers are Joanna and Nate), ingested on 2026-12-07, after the job
reported `settled`. Numbers that go beyond the run's summary are counted from
its stored pair verdicts, with each verdict's two entities mapped to the
entities active at the end. A mention count is an entity row's own count
(`entities.mention_count`): a merge does not add the mentions of the
entities it absorbs to the survivor.

- 283 active entities; the release before D167 had 176. The two speakers were
  37 and 19 active entities instead of one each. Most of them were created by
  the same-document failure that
  [D171](one_entity_per_document_and_name.md) fixes; this analysis is about
  why the merge job did not join them afterwards.
- 78 merges were applied, all into the two speakers.
- 827 verdicts between two entities of the same name said `same` and were
  still in force at the end. Their median `p_same` was 0.65 and 1 % reached
  0.80. No pair of one speaker's entities was ever judged `different`.
- The hub guard recorded 5 refusals, all of same-name pairs judged `same` at
  0.83 to 0.86 and all between entities of one speaker; the run's report
  counts 4 of them as still current at the end. The six entities in these
  five pairs are entities the job itself had built by merging: each had
  absorbed others (35, 7, 2 and 1 for one speaker, with four refused pairs
  among them; 25 and 2 for the other, with one). They are the survivors of
  72 of the 78 merges.
- The question tool returned 37 or 19 entities for a speaker on 181 of 199
  questions. The run scored 173 of 199 with the native judge (182 before) and
  186 with the Mem0-style judge (191 before).
- The identity checks made 4,860 provider calls; the release before made 35.

**Store B: a private store of 85 documents.** Only counts are published.

- 7,455 active entities, 2,327 of them not checked by the job; 89 merges
  applied.
- When recognition was shown an existing entity with exactly the mention's
  name, it joined it 336 times and created a new entity 1,232 times (79 %).
  That is D167 working as designed. The result: 670 names are shared by 2,010
  entities, so about 1,340 entities (18 % of all) duplicate a name.
- The job stored 22,898 pair verdicts. 1,450 are same-name pairs: 1,311
  `same`, 111 `insufficient`, 28 `different`. Of the 1,311, 52 had merged, 578
  had no outcome yet, and 681 (52 %) were recorded `no_action`: no merge
  followed. The evaluation reads these as verdicts below the bar; the
  outcome is also recorded for a pair skipped because an entity changed
  first, and the counts do not separate the two.
- 21,448 verdicts are pairs of different names: 18,292 `different`, 2,229
  `insufficient`, 927 `same`, of which 37 had merged and 138 had no outcome
  yet.
- Of the 716 `same` verdicts without an outcome (578 same-name, 138
  other-name), 659 were at or above 0.80 and not applied, worth up to 462
  further merges: up to about 550 merges instead of 89 had they been
  applied, and fewer if a guard refused a pair or a later verdict replaced
  it. The 659 are not split by kind, so between 521 and 578 of them are
  same-name pairs. With the 52 merged, 44 % to 48 % of the same-name `same`
  verdicts were merged or waiting at or above 0.80 on this store, and 52 %
  ended `no_action`.
- 20,412 of all 22,898 pairs (89 %) were nominated by spelling alone.
- The identity checks were 47,853 of the ingestion's 106,876 provider calls.
  The release before made 9,709 identity calls. Identity checks are now the
  largest group of calls.

So the job leaves a large share of the duplicates in place, and a large part
of its calls cannot lead to a merge. Four rules cause this. Sections 2 to 5
take them one at a time.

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
- Other name: 15 DIFFERENT in all, 3 of them among the 14 rows between 0.70
  and 0.80. By kind, the 15 are: whole versus part; a thing versus the
  document or decision about it; a thing versus a related but distinct item;
  a concept versus the table that stores it; a package versus one release of
  it.
- Other name: of the 32 SAME, 21 differ only by plural, case, hyphen, spacing,
  word order or an added generic noun; 11 are real aliases.
- Same-name rows by type of name: distinctive name, 30 of 30 SAME; numbered
  item, 12 rows with 7 SAME, 1 DIFFERENT and 4 UNCLEAR; generic word or short
  acronym, 14 rows with 6 SAME and 8 UNCLEAR.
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

**Same-name pairs fall short of 0.80 on `conv-42` with thin and with fuller
evidence.** Among the stored `same` verdicts between two entities of one
speaker that are still separate at the end:

| Pair | `same` verdicts | Median `p_same` | At or above 0.80 |
|---|---:|---:|---:|
| One side is an entity with one mention that absorbed nothing | 352 | 0.65 | 26 (7 %) |
| Every other pair | 612 | 0.69 | 118 (19 %) |

The first row is restricted to entities that absorbed nothing because only
for them does the mention count (§1) say how much the entity holds: a
survivor's count leaves out everything it absorbed. The second row mixes
verdicts on merged survivors with verdicts on entities they absorbed later,
because each verdict is mapped to the entities active at the end. 56 of the
92 `insufficient` verdicts between such entities have an entity of the first
kind on one side.

So little evidence on one side goes with lower scores, and it is not the
whole reason: four in five of the other pairs are below 0.80 as well. What
the verdicts do show is little doubt between two referents: over the 1,487
stored same-name `same` verdicts, the stored `p_different` averages 0.01 and
the stored `p_insufficient` 0.28 (both are combined over the two orders, so
the three values of a verdict need not add up to one). The question describes
`insufficient` as "the records are related or share a name, but the evidence
does not establish whether they are one referent or two". Why a given pair
scored low cannot be read from the stored verdicts, which hold no profiles.
D171 removes most single-mention entities, because a document then holds one
entity per name with all of its mentions. What `p_same` the remaining pairs
then get is not known: the second row suggests a median still below 0.80, and
the 0.65 median is a property of this run, not a constant.

**Replay of `conv-42`'s stored verdicts.** One bar is applied to every pair,
and entities joined by a qualifying pair are counted once. The table rests on
one assumption: a pair qualifies by the lowest `p_same` among its verdicts
that were in force at the end, so a verdict recorded on an entity that was
absorbed later does not count.

| Bar | Joanna entities | Nate entities | Joins of different names |
|---:|---:|---:|---|
| 0.80 | 37 | 19 | 0 |
| 0.75 | 32 | 16 | 0 |
| 0.70 | 29 | 11 | 0 |
| 0.65 | 25 | 8 | 0 |
| 0.60 | 18 | 7 | 1: a dish and a slice of it, at 0.61 |
| 0.50 | 15 | 7 | 3: the one above; two hiking-trail names at 0.59; a speaker and "turtles" at 0.54 |

Applied to same-name pairs only, no bar in the table joins different names.

Read the table as rough. Under the opposite assumption, that every stored
verdict counts for the entities its two sides now belong to and a pair
qualifies by the highest `p_same` among them, the speakers are 19 and 14
entities at 0.80 and 15 and 7 at 0.65. Neither assumption is what a
live run does. A replay ignores the order of merges, the new profile each
merge gives the survivor, the pairs that were never compared and the guards,
so it can understate merging as well as overstate it. 14 of the 37 Joanna
entities and 6 of the 19 Nate entities have no stored verdict at all, so no
bar joins them in any replay (§8); 15 and 7 are those entities plus one group
for each speaker.

**Why 0.60.** The sample has no wrong same-name row at or above it and one
below it, and below it the unclear rows are more than a third. The fixture
has no wrong same-name pair at any bar. 0.60 is also above 0.34, the lowest
value the 2026-12-03 calibration record passed, which is the floor the design
sets for any merge default
([§11 item 5](../designs/periodic_identity_convergence_design.md#11-calibration-d22)).
The evidence does not show that it is the best value: 35 clean rows give a
Wilson 95 % lower bound of about 0.90, and the fixture's 75 clean pairs give
0.95, both under the 0.97 the calibration procedure asks of a cutoff. The
sample is also weaker than its 35 suggests: 7 more rows could not be decided,
the rows were drawn in equal numbers per score band, not as the store
distributes them, and some rows share an entity. It is a
provisional starting value, chosen from live data as 0.80 was, and the next
calibration run selects it properly.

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
later check finds the same two hubs. The job's own merges add to this: a
group forms from the pairs compared so far, so several entities of one name
each become the entity a group merges into, and each then spans the
documents of everything it absorbed. On `conv-42` all 5 refusals were between
entities of that kind, the survivors of 72 of the run's 78 merges (§1). Those
are the merges that matter most, because those entities hold most of what
the store knows about the speaker.

What the guard protects against in a same-name pair is two different things
with one name, each mentioned in more than three documents, that Jev judges
`same` in both orders. An entity mentioned in four or more documents has a
fuller profile than a one-document fragment, so Jev has more to go on there.
How reliable its `same` is for real pairs of this kind is not measured.

**No calibration covers the exemption.** The calibration record's guarded
stratum could not set a bar for guarded pairs, and what it holds on this case
is synthetic: 31 same-name pairs that the hub guard would refuse, 20 labelled
`same` and 11 labelled `different` (two established records sharing a name).
At 0.60, 19 are judged `same` in both orders, all 19 correct, and none of the
11 was judged `same` in either order. Replayed on the whole fixture with the
guards and `guarded_merge_accept` unset:

| Rules | Pairs at or above their bar | Of those, not refused by a guard | Labelled `different` among them |
|---|---:|---:|---:|
| One bar of 0.80, both guards on every pair | 216 | 112 | 0 |
| D172: 0.60 for same names, hub guard on other names only | 234 | 145 | 0 |

The 145 are the 126 pairs outside the guarded stratum and the 19 same-name hub
pairs. So the exemption rests on five refusals out of five that were wrong on
real data, on synthetic pairs that show no wrong merge, and on a stated
acceptance of the remaining risk
([design §8.2 rule 3](../designs/periodic_identity_convergence_design.md#82-merges-direct-one-step-at-a-time-guarded)).
A wrong merge of this kind is visible in the merge log and is reversed by an
explicit unmerge, which also keeps the job from repeating it.

For pairs of different names nothing was measured (no guard refusal is among
store B's recorded outcomes), and the sample shows wrong `same` verdicts there
even above 0.80, so the guard stays for them.

The closure guard (both closures above `max_closure_members`, 50) is a
different check and stays for every pair (§7).

## 4. The second order is asked when no merge can follow

Every pair was asked twice, once in each record order, because the calibration
record measured that swapping the two records changes the outcome of 6.95 %
of its labelled pairs (61 of 878, at the single-order thresholds before its
refit). The
two answers are combined conservatively: the choice both orders made, else
`insufficient`, with the lower `p_same` and `p_different`.

The second answer matters only for a merge. A pair merges only when both
orders choose `same`, so once the first order has chosen `different` or
`insufficient`, no second answer can produce a merge. What the second answer
could still change for such a pair is whether a cannot-link is written: a
first `different` at or above `different_threshold` becomes a `pair_different`
link only if the second order agrees.

**The rule.** Ask the first order. Ask the second order only when the first
chose `same`. For a given pair and given answers, whether it can merge is
decided exactly as before: the same two answers, combined the same way. A
first answer of `different` or `insufficient` is the pair's verdict.

**What the rule costs: links that rest on one order.** A link keeps a pair out
of nomination while both profiles are unchanged, so that a known-different
neighbour does not take one of an entity's ten candidate slots
([§5 step 3](../designs/periodic_identity_convergence_design.md#5-nomination)).
A link never blocks an explicit merge, it stops standing as soon as either
profile changes, and a wrong link leaves the pair exactly as split as
`no_action` does. But it is checked before the stored verdict is, so it also
suppresses one thing a stored verdict alone does not: when an alias or a
linking fact changes without a profile change, a pair without a link is asked
again, and a linked pair is not. That residual already exists for every link.
Under the rule it reaches more pairs: those whose first answer is `different`
at or above the threshold and whose second answer would not have agreed. On
the fixture those are 20 pairs, all labelled `different`. This is accepted.
The alternatives are worse: confirming a link in both orders keeps the second
call for every pair that ends `different`, which is most of what the rule
saves; writing no link from one order leaves every known-different neighbour
in the candidate slots, which §5 shows is what decides which pairs are
compared at all.

**Measured on the public fixture** (878 labelled pairs, both orders recorded):

| | Both orders for every pair | Second order only after `same` |
|---|---:|---:|
| Calls | 1,756 | 1,254 |
| Pairs at or above their bar (0.60 for same names, 0.80 otherwise) | 234 | 234, the same pairs |
| `pair_different` links at 0.90 | 346 | 366 |
| Links on a pair labelled `same` | 1 | 1, the same pair |

The link precision on the fixture is 365 of 366, a Wilson 95 % lower bound of
0.985, above the 0.95 the calibration procedure requires of
`different_threshold`. 47 % of the fixture's pairs are labelled `same`, far
more than in a live store, so the fixture understates the saving.

**On the two stores.** The estimate is made on the stored verdicts, one per
pair, at two calls each. Only the combined verdict was stored, so the number
of first-order `same` answers has bounds, not a value: at least the pairs that
ended `same`, at most those plus the pairs that ended `insufficient`.

| Store | Stored pairs | Ended `same` | Ended `insufficient` | Their calls with both orders | Their calls under the rule | Saved |
|---|---:|---:|---:|---:|---:|---:|
| B | 22,898 | 2,238 | 2,340 | 45,796 | 25,136 to 27,476 | 40 % to 45 % |
| `conv-42` | 1,696 | 1,490 | 100 | 3,392 | 3,186 to 3,286 | 3 % to 6 % |

The provider ledgers count more identity calls than twice the stored pairs
(47,853 on store B, 4,860 on `conv-42`), because the table keeps only each
pair's latest verdict and a pair is asked again when a profile changes. The
percentages are therefore a share of the stored pairs' calls, not a forecast
of the ledger. `conv-42` saves little because 88 % of its stored verdicts are
`same`: they are the speakers' fragments. On store B, where 94 % of the stored
pairs have different names and 80 % ended `different`, the rule removes 40 %
to 45 % of those calls.

**Why "chose `same`" and not "can still reach the pair's bar".** A stricter
rule would skip the second order whenever the first `p_same` is already below
the pair's merge bar. It could save a little more. On store B at most 1,490
pairs (6.5 % of the pairs, 3.3 % of their calls) ended `same` below 0.80, the
one bar of that run: 752 other-name and 681 same-name pairs recorded
`no_action`, which the evaluation reads as below the bar (§1), and 57 had no
outcome yet and were below it. Under D172's bars fewer are below their own
bar, because a same-name pair between 0.60 and 0.80 is not, and only those
whose first answer was already below it would be spared. It would also make
what is asked depend on the bars. A verdict stored from one order would then be incomplete whenever
a bar is lowered later, and the job would have to detect that and ask again.
With the chosen rule every stored `same` rests on both orders, so a bar can be
changed and applied to stored verdicts without a call.

**Stored verdicts.** The state shown to Jev and its fingerprint are unchanged,
so a stored verdict stays usable. A stored two-order `same` is what the rule
would produce. A stored two-order `different` or `insufficient` is at least as
cautious as the first answer alone.

## 5. Which pairs are compared

A check compares an entity with at most `name_candidates` (10) entities found
by spelling, best similarity first, and five found by profile vector. Every
entity with the same name matches at the top similarity, and equal
similarities were ordered by entity id, which is random. So once a name has
more than 11 entities, every one of them is compared with the same ten
arbitrary entities, and most pairs are never compared.

**On `conv-42`.** 124 of the 666 possible pairs among one speaker's 37
entities had a verdict, and 41 of the other speaker's 171. Counting only the
23 and 13 entities that have any verdict, it is 124 of 253 and 41 of 78: about
half.

**What happens to a verdict whose entity is absorbed.** The job applies one
merge per group per run, into the group's oldest entity; the group's other
qualifying pairs wait. If an entity of a waiting pair is then absorbed, the
stored verdict describes two entities that are no longer both active. It is
never read again, and no merge is inferred from it: a merge needs a verdict on
the two entities as they are now. `conv-42` holds 305 such verdicts, `same` at
or above 0.80 with no outcome. 167 are between entities that have since ended
up in one entity. 138 are between 31 pairs of entities that are still apart,
102 of them between two entities that had each absorbed others.

For 29 of those 31 pairs the store also holds verdicts that were applied,
between the survivors or entities they absorbed: 5 pairs hold a hub refusal,
and each of the other 24 holds a `same` at or above 0.60 that ended
`no_action`. 2 pairs hold nothing else. The export has no times, so it does
not show which verdict came first. It does show that for most of the pairs
that stayed apart the store holds a verdict that was applied and led to no
merge, on the bar or on the hub guard. Those two rules (§2, §3) are the main
cause.

The comparison itself is not guaranteed, though. The survivor is checked
again because its profile changed. The entity that was left is checked again
only if it had nominated the waiting pair itself; if only the absorbed entity
had, it has no open check. And each check sees only its ten candidates: with
the order by id nothing puts the survivor among the other entity's ten, or
that entity among the survivor's.

**The rule.** Order equal spellings **oldest first** (creation time, then id)
instead of by id. The survivor of a merge is always the oldest entity of its
group, so the order prefers the entities that others merge into. Take the
entities of one name, where no cannot-link stands among them and no older
entity of another name holds the name as an alias:

- spelling compares each with the ten oldest others, and the oldest ten
  with each other and the eleventh;
- a pair found by spelling among them therefore includes one of the oldest,
  and so does the survivor of its merge;
- so an entity that was left and nominates again finds the survivor among its
  candidates, and an entity that was only nominated by others is itself among
  the oldest, where the survivor's own check finds it.

This is a change of one sort key. It adds no table, no setting and no path,
and a check costs what it cost before. Its one-time cost: wherever more
eligible candidates tie than the limit of ten keeps, an entity gets
candidates it was never compared with, at most ten per entity.

It is a preference, not a guarantee. An exact match on an alias ties with an
exact match on the name, so older entities of other names that hold the name
as an alias take slots too. A cannot-link removes a candidate for its own pair
only, and the slot goes to the next oldest: an entity linked to one of the ten
oldest is compared with the eleventh. And the five candidates found by
profile vector are not ordered by age.

**What it gives up.** By spelling, two younger entities of a large name are
mostly not compared with each other; they meet through the oldest, through
the vector candidates, or where a cannot-link freed a slot. Under the order by
id some such pairs were compared: with twelve entities of a name and no
cannot-link among them, the two youngest could nominate each other, and now
they do not. A merge whose only qualifying pair is between two younger
entities is therefore mostly no longer found by spelling. That is accepted, because
it concerns entities that qualify with none of the ten oldest of their name.
If the ten oldest entities of a name merge with nothing and are not judged
`different` either (a cannot-link would free their slots), the younger ones
are compared with nothing else by spelling. That limit comes from the cap of
ten, and the order by id had it too, around ten arbitrary entities. An entity whose pair with the oldest did
not qualify has finished its check, and it is compared with the grown survivor
again only when its own profile changes or when it moves into the survivor's
own ten candidates, which happens as older entities are absorbed or linked as
different. No mechanism is added for these. The next run counts how often they
occur (§6, item 4).

## 6. Nomination sources are left as they are

89 % of the stored pairs on store B were nominated by spelling alone, and
pairs of different names took 21,448 checks for 37 applied merges. That
suggests spelling nomination of different names is mostly waste. But the
measurements hold no count of `same` verdicts or merges per nomination
source. A cut made without that number could remove real merges:
of the 32 other-name rows the labeller marked SAME, 21 differ only by plural,
case, hyphen, spacing, word order or an added generic noun, which is what
spelling nomination finds.

The one cut that cannot lose a merge on given answers is the rule of §4: a
pair whose first answer is not `same` cannot merge, so its second call is
dropped. It applies to every nomination source.

**What the next run must count:**

1. Verdicts, `same` verdicts and merges by nomination source (spelling only,
   vector only, both), split into same-name and other-name pairs.
2. For other-name pairs nominated by spelling alone, the same three numbers by
   band of spelling similarity.
3. Hub-guard refusals of other-name pairs, with a labelled sample of them.
4. For each name shared by several entities after settling: how many entities
   have a published profile, how many of their pairs have a verdict, and how
   many entities remain.

All four are counted on the verdict table after settling, with no change to
the engine. The unit is the stored row: one per pair, its latest verdict. Its
`nominated_by` is the union of the sources that nominated the pair, from
either entity, when that verdict was asked, and a merge is counted on the row
whose outcome says it merged. So these are yields per stored pair, not per
call. The spelling similarity of item 2 is not stored; it is recomputed from
the two entities' spellings after settling, which a merge may have changed, so
item 2 is a proxy and must be reported as one. If a later decision to cut a
band needs exact numbers per call, that decision adds the capture.

The counts are a diagnostic, not a decision rule. A stored row names the
sources that nominated the pair when its verdict was asked, not the source
behind a later reuse of that verdict, and the per-name counts of item 4 do
not tell a pair the limit left out from one whose check was missing or whose
verdict is out of date. They show where the stored `same` verdicts and
merges are. A cut to a source or a band is a separate decision, which says
what further evidence it needs. Item 3 informs whether the hub guard is worth
keeping for different names. Item 4 measures the limits in §5 and §8.

## 7. Can one name in about 30 documents converge?

Take a name that appears in 30 documents. After D171, recognition creates at
most one entity per document for it, so about 30 entities carry the name, and
several of them span more than three documents. Each rule that could keep
them apart:

| Rule | Effect on this name |
|---|---|
| Merge bar | A fragment merges when Jev says `same` in both orders with the lower `p_same` at or above 0.60, against the profile the oldest entity has at that time. This is the model's judgement, not a cap. |
| Hub guard | Not applied to same-name pairs. |
| Closure guard | Refuses only when both sides are already groups of more than 50 merged entities each, of whatever names. The fragments of one name are absorbed one at a time into the oldest entity, so the other side of each merge is one fragment or a small group. The guard is reached only by two groups that each grew past 50 separately. |
| Star rule | One merge per group per run, always into the oldest entity. 30 entities take at most 29 runs. This costs time, not merges. |
| Candidates per check | Ten by spelling, equal spellings oldest first (§5). Where nothing else takes the slots (no older entity of another name that holds the name as an alias, no cannot-link), each of the 30 is compared with the oldest ten, which include the entity the others merge into. |
| Batch, budget, backoff | Time only; a failed call is retried and never becomes a refusal to merge. |
| Entities without a profile | Never compared (§8). |

So no cap stops the name from converging by itself. What can keep entities
apart is the model's judgement on a pair, the limits of §5 (slots taken by
entities of other names, or ten oldest entities that merge with nothing), and
a missing profile.

## 8. What stays split

- **Entities without a published profile.** The job compares only entities
  that have a profile, and an entity has one only when at least one fact about
  it survived
  ([design §14](../designs/periodic_identity_convergence_design.md#14-non-goals-and-documented-boundaries)).
  On `conv-42`, 14 of the 37 Joanna entities and 6 of the 19 Nate entities
  have no stored verdict of any kind; each has one mention and absorbed
  nothing. A settled
  job has checked every entity that has a profile, and such a check compares
  the entity with up to ten entities of its name. The likely reason is
  therefore that these 20 have no profile. That is an inference from the
  job's rules: the export of stored verdicts has no profile fields, so it
  cannot be confirmed. The same-document
  failure D171 removes created most of the speakers' entities (87 and 47 for
  the two names), so most of these are probably its product. D172 does not
  change this boundary.
- **Same-name pairs below 0.60 or judged `insufficient`.** They wait until a
  profile changes.
- **Entities of a large name that are not compared again** (§5).
- **Pairs of different names.** Their bar, their hub guard and their
  nomination sources are unchanged.
- **The identity question.** A `p_same` near 0.65 on a same-name pair comes
  with a `p_different` near zero (§2): the verdicts show little doubt between
  two referents, and that is what the lower bar relies on. Rewording the
  question so that it separates
  better is the follow-up already planned in the
  [delivery order](../plans/periodic_identity_convergence.md#follow-up-after-the-flip-identity-question-rework-and-recalibration);
  it needs a paid calibration run and is not part of D172.

## 9. Alternatives considered

| Alternative | Why not |
|---|---|
| Lower `merge_threshold` to 0.60 for every pair | The sample has 7 wrong other-name rows of 28 between 0.60 and 0.80, and the `conv-42` replay joins a dish with a slice of it at 0.61. |
| Use `guarded_merge_accept` as the lower bar | It is read only for a pair that already reached `merge_threshold` and that a guard refused. It cannot lower a bar. Set to 0.80 it would switch off both guards for every pair, including two established entities of different names. |
| Keep the hub guard for same-name pairs and raise `hub_document_cap` | Any cap is reached by a name that appears in more documents than the cap, and then two fragments above it can never merge. |
| Keep the hub guard for same-name pairs above a higher bar | It needs a calibrated bar for guarded pairs, which the record could not set (no real guarded `same` pair), and it would again leave a 29-document name split below that bar. |
| Count a pair as same-name when the two closures share any alias | An alias is recorded whenever recognition matched a mention to an entity, so a shared alias is weaker evidence than a shared canonical name, and it is not what the sample measured. |
| A different bar by type of name (distinctive, numbered, generic) | It needs a classifier for names. The sample is too small to set three bars, and its only wrong same-name row is below 0.60 in any case. |
| Skip the second order whenever the first cannot reach the pair's bar | Saves a little more and makes stored verdicts depend on the bars (§4). |
| Require both orders for a cannot-link as before | It keeps the second call for every pair that ends `different`, which is most of the saving (§4). |
| Write no cannot-link from one order | Known-different neighbours would keep their candidate slots at every check (§4, §5). |
| Carry a waiting verdict over to the survivor | That is a merge on a verdict about an entity that no longer exists on its own, which the job never does: the survivor's evidence is different, and one wrong verdict would chain. |
| Queue again every entity whose stored verdict against a changed survivor is out of date | A new query and a new kind of request, for a case not measured yet (§5, §6 item 4). |
| Compare every same-name entity with every other, outside the candidate limit | Quadratic in the entities of a name. Oldest first reaches the survivor without it (§5). |
| Raise `name_candidates` | Costs calls at every check of every entity, for every name, to help names with more than 11 entities. |
| Cut spelling nomination of different names | No yield data (§6). |
| Merge same-name entities that have no profile | That is joining by name alone, which D167 removed because it produced the over-merged entities of the earlier release. |

## 10. What changes for a store, and what re-runs

- One new setting, `same_name_merge_threshold` (0.60). It joins the
  convergence generation, and `IDENTITY_CONVERGENCE_VERSION` moves to
  `identity-convergence-2026.12b` because outcome and nomination rules
  changed.
- A new generation makes setup queue every entity that has a profile once.
  Each is checked as usual. A nominated pair whose stored verdict still
  matches (same key, and the same aliases and linking facts) costs **no
  provider call** and is applied by the ordinary rules: a same-name `same`
  between 0.60 and 0.80 and a same-name pair the hub guard had refused are now
  merge-worthy, and then go through the star rule and the closure guard like
  any other. A stored verdict whose pair is not nominated is not read; nothing
  replays every stored verdict.
- The reseed is not free of calls. The new order of equal spellings nominates
  pairs that were never asked, wherever more eligible candidates tie than
  the limit keeps; a pair whose aliases or linking facts changed since its
  verdict is asked; and each merge normally changes the survivor's profile,
  after which its pairs are asked again as after any merge. A survivor whose
  profile comes out unchanged still holds the absorbed entity's aliases and
  linking facts, so its pairs can be asked again as well.
- No table, column, index or migration. `orders_asked` already allows 1 and 2.
  The verdict key, the state fingerprint, the question and the pinned Jev
  release are unchanged.
- No extraction, chunking, embedding, normalizer or resolver identity changes
  (CLAUDE.md Rule 4): nothing is re-extracted or re-embedded except the
  survivor profile every merge already refreshes.
- The LoCoMo protocol stays `RS-LoCoMo-Full-v49` and pins the new threshold
  ([LoCoMo §8.2](../designs/locomo_benchmark_design.md#82-d167-recognition-qualification)),
  under the one stated exception that also covers D171's pin: no Full-v49
  result is published. The protocol fingerprint hashes the identity
  environment and bindings, so a run recorded with the earlier pins cannot
  be continued, and the current checkout does not load a run that settled
  under the earlier generation.
