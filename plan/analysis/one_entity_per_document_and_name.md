# One entity per document and name

**Status:** analysis (non-binding). Binding contract:
[entity identity §3.1.2](../designs/entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167)
and [§3.3.2](../designs/entity_identity_and_retrieval_design.md#332-parallel-resolution-commits-a-match-against-its-decision-snapshot-d151).
**Decision:** [D171](../../decisions.md#d171-one-entity-per-document-and-name).
**Date:** 2026-12-07.

## 1. The rule and what happened to it

D167 (conservative recognition) creates a new entity whenever it is not sure
that a mention is an existing one, and relies on D166's periodic convergence to
merge the duplicates later. One rule keeps that affordable: **inside one
document, once a name has an entity, every later mention of that exact name
gets the same entity, without a model call** (`document_replay`). The D167
analysis states the bound it gives: recognition creates at most one entity per
document and exact canonical name
([§8.1](conservative_recognition_split_early_merge_late.md#81-entity-counts-before-convergence)).

Release 0.22.24 (resolver `resolver-2026.12a`) does not keep that bound. The
evidence is one LoCoMo conversation (`conv-42`, public benchmark data: 29
session documents, the speakers are Joanna and Nate), ingested on 2026-12-07
with the 29 documents uploaded within 16 seconds and processed in parallel:

- Decisions by `recognition_basis`: `document_replay` 843, `t4_unsure` 169,
  `mint_no_candidates` 128, `mint_names_only` 62, `t4_match` 54, `t4_new` 2,
  `t3_match` 1.
- The name `joanna`, present in all 29 documents: 466 decisions and **87 new
  entities**. The name `nate`: 399 decisions and 47 new entities. The release
  before D167 ended with one entity for each speaker.
- New entities per (document, name): 262 pairs created one, 27 created none,
  and 13 pairs created 2, 2, 4, 5, 5, 7, 8, 8, 10, 10, 12, 12 and 14.
- After D166's job settled, 37 active `joanna` entities and 19 active `nate`
  entities remained. 31 of the 37 held one to three mentions.

The decisions for `joanna` in the worst document, in commit order:

```
 time     | method   | basis           | new | entity | confidence
 54.488   | T4_small | t4_match        | no  | 162797 | 0.84
 55.198   | T0       | document_replay | no  | 162797 | 0.84
 56.220   | T4_small | t4_match        | no  | 02d61e | 0.55   <- a second entity for the name
 00.179   | T4_small | t4_unsure       | yes | 0ff474 | 0.84
 00.700   | T4_small | t4_match        | no  | 02d61e | 0.54
 01.702   | T4_small | t4_match        | no  | 02d61e | 0.61
 02.277   | T4_small | t4_match        | no  | 02d61e | 0.56
 02.567   | T4_small | t4_match        | no  | 259502 | 0.64
 02.917   | T4_small | t4_unsure       | yes | ffb385 | 0.75
 05.026   | T4_small | t4_unsure       | yes | c179ce | 0.95
 ... 11 more t4_unsure mints and 4 more t4_match in the next 13 seconds; no replay again
```

In the first two decisions of each (document, `joanna`) pair, replay started
in 26 of the 29 documents. It was switched off later, by a second entity.

## 2. Mechanism

The resolver decides a mention in up to three steps
([§3.3.2](../designs/entity_identity_and_retrieval_design.md#332-parallel-resolution-commits-a-match-against-its-decision-snapshot-d151)):
a short transaction under the name's lock that reads the document's bindings
and the candidates, a model call with no lock held, and a second short
transaction under the same lock that commits.

1. Two mentions of one name in one document are resolved at the same time.
   Both read the document's bindings before either has committed, so both see
   "this document has no entity for the name" and both ask the model.
2. The first commits a match to entity A. The document now has an entity for
   the name.
3. The second gets a match to a different entity B. The match path commits
   after checking only that B is still active. It does not read the
   document's bindings again. D151 chose this on purpose: "a peer document
   anchor arriving during inference does not erase this decision; conflicting
   memberships remain visible and disable future T0 reuse normally."
4. The document now has two counted entities for the name. Replay requires
   exactly one, so it is off for this name in this document from here on.
5. Every later mention of the name therefore asks the model again. An unsure
   answer mints. The mint's own check passes, because nothing changed between
   its snapshot and its commit, and each mint adds one more counted entity.

Step 3 opens the conflict; step 5 turns it into one entity per mention.

## 3. Why the accepted design allowed it

Two accepted clauses each look careful on their own.

- **A completed match survives a peer anchor (D151).** D151 removed a real
  problem: every profile or alias change used to invalidate paid model
  decisions and caused retries and dead letters. It listed "peer anchor" among
  the changes a match may ignore.
- **A conflict sends later mentions to the ordinary cascade (D102, kept by
  D167).** When D102 wrote this, the cascade was match-biased (D100): a
  mention in a conflict document almost always matched one of the existing
  entities. Under D167 the cascade mints when unsure. The same clause now
  means "a conflict turns every unsure mention into a new entity". D167's
  failure mode 4 says so and calls it bounded by the name's mentions in the
  document, which for a speaker's name is the whole document.

D167 treated a conflict as a rare state reached through a second person with
the same name or an explicit split. The race in step 3 reaches it in ordinary
parallel ingestion.

## 4. What the fix must guarantee

> A recognition decision (an automatic decision for one mention) for a
> (document, canonical name) pair that has an entity resolves to one of the
> pair's entities, creates no entity and leaves the pair's entities as they
> were. A recognition decision gives a pair an entity only when the pair has
> none.

It must hold whatever the timing of concurrent mentions, merges, removals
and commits, so it has to be enforced where the decision commits, under the
locks that already serialize commits for the name and changes to the
document. The owner's constraints: no new table, queue, lock or setting; no
lock held across a model call (D99, D151); no migration of existing stores.

Two things stay outside the guarantee and are stated instead. Which of
several mentions resolved at the same moment makes the first decision depends
on timing; the number of entities does not. And a pair can become empty
again, when a version removal takes away every claim that mentioned the name
or forget retires its entity; its next mention then makes a new first
decision. The bound is one entity per pair while the document has live
testimony for the name.

## 5. Alternatives

| | Alternative | Verdict | Why |
|---|---|---|---|
| A | Only make the match path read the bindings again at commit | Rejected as incomplete | Closes the race of §2. A document that reaches several entities another way (an unmerge, decisions written by 0.22.24, a rebuild) still mints once per unsure mention, and a sole entity whose anchor is no longer valid (§6.3) still sends mentions to the cascade, where one mint opens a conflict. |
| B | Hold the name's lock, or a per-document lock, across the model call | Rejected | D99 and D151 forbid a lock across provider latency; it makes every mention of a common name wait for one call at a time. |
| C | Mark the pair "being decided" so later mentions wait for the first | Rejected | New state that a crashed worker leaves behind; needs expiry, which is a timing rule. |
| D | A unique constraint on (document, name) | Rejected | An explicit decision may legitimately give a document two entities with one name, and it is a schema change. |
| E | Mint in a conflict as today, and let D166 merge the fragments | Rejected | This is the measured failure: 87 entities for one speaker. |
| F | **Decide every mention from the pair's entities, and commit only against the state the decision was made from** | **Chosen** | One comparison at commit, under the existing lock; no new state. |
| G | F, with the archive and version-removal races of §6.6 stated as residuals | Rejected | The archive race gives a pair a second entity without any explicit act, and the removal race lets withdrawn testimony choose a pair's entity. One predicate under a lock the resolver already holds closes both. |

## 6. The chosen rule

The binding text is in the design. This section gives the reasoning for each
part.

### 6.1 The commit check

Every decision made outside the lock (T3 or T4) is committed only if the
pair's set of entities, read again in the committing transaction, equals the
set the decision was made from. Otherwise the attempt is dropped and the next
attempt starts from the current state.

For §2 this means: the second mention finds that the pair now has entity A,
drops its match to B, and its next attempt replays A in its first transaction
with no model call. The first committer wins; the order of the model answers
does not matter.

D151's reason for letting matches survive concurrent change was the cost of
asking the model again. This check does not bring that cost back. The only
change that drops a match is a change to the entities of the mention's own
document and name, and the attempt that follows needs no model call when the
pair now has one entity. Profile, alias and candidate changes, and anchors in
other documents, still leave a completed match alone.

What it costs: the model calls of mentions that were in flight when the
pair's entities changed are paid and their answers discarded. That happens at
the pair's first decision, bounded by how many mentions of the name were
being resolved at that moment (the worker concurrency), and again only if a
merge, an unmerge or a rebuild changes the pair's entities while a mention of
the name is being resolved.

### 6.2 Several entities: never a mint

After this change, automatic decisions cannot give a pair a second entity.
Several entities for one pair come only from explicit decisions (an unmerge
restores an absorbed entity beside the survivor) or from decisions recorded by
`resolver-2026.12a`. The rule for that state:

- Nothing is minted.
- The model is still asked, about the pair's own entities: they are the
  candidates, with their current profile evidence, and the question is the
  ordinary T4 question. The list is the default, then the entities with
  profile evidence, then the rest, cut at the blocking limit but never below
  two, so an entity with evidence is in it whenever one exists. If the model
  confidently matches one of them, that match is committed. A document with two people called Jan keeps telling them apart
  when the evidence allows it.
- Any other answer (unsure, new, below the threshold) commits the pair's
  **default** entity, recorded with the new basis `document_default`.
- The model is asked only when an entity other than the default has profile
  evidence. Otherwise no answer could name another entity, so the default is
  committed in the first transaction without a call.

Why the pair's entities are the candidates, and not the registry's
candidates for the name. An answer outside the pair could not be committed,
so other candidates only take probability away from the entities that can
be, and a correct match among the pair's entities then falls below the
threshold more often. The registry's list is also bounded and may not
contain the pair's entities at all: it is cut at the blocking limit, and it
finds an entity through its own aliases, while a merge moves no alias, so a
survivor whose aliases for the name all belong to absorbed members is not an
exact-name candidate. The threshold `t4_match_accept` was calibrated on
bounded candidate snapshots of several sizes with this question, state
layout and release; a snapshot made of the pair's entities is one more such
snapshot.

Alternatives for this state: always commit the default without asking
(cheap, but a human split would be undone silently for every later mention,
which replay rule 2 of D167 exists to prevent); ask about the registry's
candidates (the reasons above); mint (rejected above).

**A default can be wrong.** It assigns a mention with no evidence that chose
between the pair's entities. In a document that holds a real split, a mention
the model cannot place goes to the default, which may be the other person;
a mention of a third person with the same name goes to one of the two as
well. This is the trade D102 made for a second same-named referent after an
anchor, extended to a recorded split: a wrong assignment inside one document
and one name, instead of one new entity per mention. The decision records
confidence 0.0, so an audit that filters by confidence finds every default,
and the split's two entities stay two.

**Which entity is the default.** It has to be deterministic and should not
move by accident. Options considered:

- *The entity with the earliest anchor.* An anchor is the row's most recent
  confident decision or mint: the binding upsert replaces an anchor with a
  newer one, so that the trigger and the rebuilds agree whatever order
  decisions commit in. A confident match in the conflict state therefore moves
  that entity's anchor forward, and "earliest" would then point at the other
  entity: the default would move away from the entity the document has just
  confirmed.
- *The oldest entity* (D166's choice of merge survivor). After an unmerge it
  picks the old survivor rather than the entity the document itself decided.
- *The lowest entity id.* Stable, but arbitrary.
- **The entity with the most recent valid anchor: chosen.** It reads as "the
  entity the document most recently decided with confidence", and it changes
  only when a new confident decision is committed. When no entity of the pair
  has a valid anchor, the lowest entity id among the entities that counted
  rows give decides, so an entity that joined only through a history row
  (§6.5) is never the default. The default is read in the transaction that
  commits the decision, so it reflects a confident decision that a peer
  committed while the model was answering.

### 6.3 One entity: replay does not depend on the anchor

In D167 replay needed exactly one counted row **and** a valid anchor on it: a
current confident match or mint whose claim a live version still carries.
Otherwise the mention took the cascade. With D167's cascade that is a mint
when unsure, the new entity is a second counted row, and the pair is in
conflict for good.

That path is ordinary: version 1 of a document mints Caroline in a paragraph
that version 2 rewrites, while other paragraphs that mention her are
unchanged. When version 1 is removed, the rebuild keeps her row (the replays
are still live) but not its anchor (the mint's claim is gone). The next
mention of Caroline would take the cascade.

The invariant leaves no choice: a pair with one entity resolves to it.
Asking the model could only produce an answer that is not allowed. The anchor
keeps two roles: it is the source decision a replay cites, and it orders the
default of §6.2.

What made anchor validity matter in D167 is covered elsewhere. Rows written
under the old match-biased contract (`document-t0-v1`) are not counted at
all. Every counted row comes from a confident match, a mint, a replay of one
of those, or an explicit decision. Rows of removed testimony are removed by
the rebuild that runs inside version removal, and automatic decisions are
made only for live testimony (§6.6).

### 6.4 A merged entity counts as its survivor

D102 dropped a document's row when its entity was merged ("rather than
guessing a redirect"). The next mention of the name then made a new first
decision. In D102's time merges were rare. Under D167 a merge is the expected
fate of most document entities: D166 merges each document's fragment of a
person into one survivor. Dropping the row means that every document asks the
model again for each name the first time it is mentioned after the merge
(in a later version, or in the same ingestion when the merge job runs
meanwhile), and mints again when the answer is unsure. That is the same
defect at a lower rate, and it depends on when the merge job runs.

Following the redirect is not a guess. A merge says that the two ids are one
entity; the match path already follows redirects to the live root before it
commits. So a counted row contributes the live root of its entity, and a
replay resolves to that root.

If the merge is later reversed and a mention was replayed to the survivor
while it stood, both the restored entity and the survivor are bound to the
document, the pair has two entities, and §6.2 applies: the model is asked,
nothing is minted, and the default is the restored entity unless the survivor
has a valid anchor of its own in the document (replays never anchor).
Mentions replayed to the survivor stay with the survivor, as every decision
made after a merge does
([D166 §8.4](../designs/periodic_identity_convergence_design.md#84-explicit-decisions)).
If no mention was replayed meanwhile, the pair has the restored entity alone.

### 6.5 Replay rule 2 becomes part of the definition

D167's second replay rule refuses replay when an explicit cannot-link
separates the anchored entity's closure from the closure of another entity
bound to the document and name under any contract, including an uncounted
`document-t0-v1` history row. It exists for an unmerge that wrote no decision
in the document. Its fallback was the cascade, which may mint.

The rule stays, restated as part of the definition: when the counted rows
give the pair an entity, the live root of a history row is one of the pair's
entities if an explicit cannot-link separates its closure from the closure
of another entity bound to the pair, counted or not. The pair then has
several entities and §6.2 applies: the model is asked, which is what the
rule is for, and nothing is minted.

The test must not depend on which rows are counted, because a recognition
decision can change that: a match to a history row's entity raises its row
to a counted one. Two earlier forms of the test failed on this. A test that
ran only while the pair had one counted entity dropped a second separated
entity as soon as the first was matched. A test against the counted
entities only let a match add an entity: with a counted A, history rows for
B and C, a link between A and B and one between B and C, the pair was A and
B, and a match to B made C separated from a counted entity and so a third
member. Tested against every other bound entity, the pair is A, B and C
from the start. The price is that a split between two history entities
makes both count even when neither is separated from the counted one, so
such a document asks the model where D167 would have replayed. A pair
without a counted row has no entities: its next mention makes a first
decision through the cascade, where the history entities are ordinary
candidates.

### 6.6 Only live testimony decides

The first review of this design found two ways in which a late decision
breaks the rule with no explicit act, both through the document's life
cycle. The first gives a pair a second entity; the second lets withdrawn
testimony choose a pair's entity.

- **Archive.** Archiving a document clears its binding rows. The resolver
  checked only that the lineage was not removed, so a mention resolved after
  the archive read an empty pair and made a second first decision. Unarchive
  rebuilds the rows from the retained decisions and restores both entities.
- **Version removal.** Removing a version rebuilds the pair from the
  decisions the surviving versions carry. A decision for a claim of the
  removed version that commits afterwards adds a row. D167 called that a
  residual that the next rebuild clears. Under §6.3 it is not: a mention of a
  surviving version replays the row's entity, that replay is live testimony,
  and every later rebuild keeps the entity.

Both are closed by one check in both of the resolver's transactions: the
mention's claim must still be carried by a live version of a lineage that is
neither removed nor archived. This is the predicate the rebuilds already
use, evaluated under the lineage row lock that the resolver already takes
in shared mode and that version removal, archive and forget take
exclusively. Either the life-cycle change committed first and the mention is
refused, or it waits for the decision and then clears or rebuilds the rows
with that decision visible. The carriage test has to be a statement of its
own after the lock is granted: at `READ COMMITTED` the locking statement
reads a snapshot taken before it waited, and would miss a removal that
committed during the wait.

A refused mention writes nothing; the resolver raises the error it already
raises for a removed lineage, and the normalize item fails, is retried
within its ordinary budget, and is dead-lettered when that runs out. This
makes recognition the one stage that does not finish for an archived
document, where D159 let all in-flight work finish. Three consequences were
checked, the second and third found by the second review:

- The version's chain stops at normalization. No fact of that version is
  applied, because the stages that apply facts start only when all its
  claims are normalized, so there is no late work that a reconcile would
  have to retire.
- A sync cycle's finalization waits for unfinished normalize rows, and a
  dead-lettered one counts as unfinished. An archived document, or a removed
  version, would hold its cycle open for good. The finalization check now
  ignores normalize rows of a removed version or of a removed or archived
  lineage, as its neighbouring checks already ignore their other work.
- Unarchive reopens work that dead-lettered since the archive, in a
  statement that runs before it takes the lineage lock. An item refused just
  before the unarchive that records its last failure just after that
  statement would stay dead-lettered on a live document. The statement
  therefore also gives every unfinished normalize item of the document one
  more attempt and holds those rows until the unarchive commits: a failure
  recorded later is not a last one, and an item nobody had claimed cannot
  be claimed while the document is still archived.

Archiving a document in the middle of its ingestion therefore leaves
dead-lettered normalize items until the document is unarchived or
forgotten. The alternatives were weighed against that. Letting the item
succeed without recognizing would let the chain run on with part of the
version missing, and a success recorded after the unarchive would be lost
silently, where a dead letter is visible. Deciding for an archived document
against rows rebuilt on the fly would need the cleared rows back, which is
what archive removes on purpose (D166's hub count must not include archived
documents).

What remains is stated in the design: an explicit decision (an unmerge
restoring a snapshot mention) is written without this check and can leave a
row for testimony that is no longer live until the next rebuild. It cannot
create an entity.

### 6.7 Only a ready projection decides

The rule reads the binding projection. Under D167 a deployment whose
projection was not ready (binding generation unset or `document-t0-v1`,
during setup's pass or a repair) decided mentions without replay, and D167
relied on setup to keep workers from starting. A resolver that decides
without the projection has no rule to keep. It now refuses the mention with
a retryable error at any generation other than `document-t0-v2`, so the
guarantee does not depend on how a deployment tool orders setup and workers.
New deployments are created at `document-t0-v2`, so this affects only a
deployment that is being repaired.

The generation is read under the document's lineage row lock. A repair
clears it first and then replaces each document's rows under that document's
lineage lock, taken exclusively. A resolver transaction that read
`document-t0-v2` just before the clear therefore commits before its
document is replaced, and the replacement sees its decision; a later
transaction, including the second one of an attempt that straddles the
clear, is refused. The check comes before the lookup of an already committed
decision, so nothing at all is returned at an unready generation.

## 7. Identity strings

- `RESOLVER_VERSION` becomes `resolver-2026.12b`. The commit rule and the
  meaning of `document_replay` change, and D151 set the precedent that a
  commit-policy change is a new resolver generation. The registered definition
  (tiers, thresholds, the pinned Jev release, the question version) is
  unchanged, so `t4_match_accept` and its calibration record stay valid:
  the question, the state layout and the release are the ones it was measured
  on.
- The `commit_policy` feature of decisions made outside the lock becomes
  `document-pair-v1`.
- `recognition_basis` gains `document_default`. It does not anchor.
- The binding contract stays `document-t0-v2`. No row's meaning changes, the
  trigger and the upsert are untouched, and there is no migration.
- The LoCoMo protocol stays `RS-LoCoMo-Full-v49` with its `resolver_version`
  pin corrected to `resolver-2026.12b`
  ([LoCoMo §8.2](../designs/locomo_benchmark_design.md#82-d167-recognition-qualification)).
  The protocol's own rule calls a changed pin a new protocol identity. The
  exception is stated there: no Full-v49 result is published or kept as a
  baseline, a Full-v49 artifact is identified by the name together with its
  protocol fingerprint (which hashes the pin), and every command refuses a
  run whose fingerprint differs from the current pins. A new protocol name
  would rename some sixty references for a protocol that has no result yet.
- D22's acceptance curves are stored per resolver version, so
  `resolver-2026.12b` starts with none and the resolution suite is recorded
  under it before its numbers gate anything. The suite scores the pairwise
  recognition answer (`judge_pair`), which has no document state and does
  not change. It cannot see defaults or discarded answers, and nothing
  measures those separately. The LoCoMo identity snapshot gains a
  per-document regression check for the measured failure (first decisions
  and entities created per document and name, with the coverage of the
  decisions it counted), read before the settle step so that merges cannot
  hide it. It does not prove the rule: a replay to a wrong entity would pass
  it. The resolver's tests assert the committed targets and the rows.

No reuse boundary of CLAUDE.md Rule 4 is crossed: no extraction, chunking,
embedding or normalizer identity changes, existing decisions stay in force,
and nothing is re-run on an existing store.

## 8. Not handled, on purpose

- **How often the first mention of a name in a new document is answered
  "unsure".** That decides how many fragments D166 has to merge and is
  measured separately. This change only guarantees one entity per document
  and name.
- **Two different people with one exact name in one document.** After the
  first decision every mention goes to the first entity. D102 accepted this
  and D167 kept it. In a document that holds a recorded split, a mention the
  model cannot place goes to the default (§6.2).
- **Stores written by `resolver-2026.12a`.** Their pairs with several
  entities are conflicts under the new rule: no further mint, and D166's
  merges reduce them. Nothing is migrated; evaluation stores are rebuilt.
- **A race that belongs to forget.** A forget sweep finds the entities that
  only the forgotten document mentions and then retires them. It holds the
  identity epoch in shared mode, as the resolver does, so a match or replay
  can commit between the two steps and name an entity that is then retired.
  That row leads to a retired entity, gives its pair no entity, and the
  pair's next mention makes a first decision. The window is one sweep
  transaction, the race exists without this change, and closing it means
  changing the sweep, not the resolver.
- **An explicit decision for testimony that is no longer live.** An unmerge
  restores a snapshot mention by writing an explicit decision, without the
  check of §6.6. When the mention's claim was withdrawn by a version removal,
  or its document is archived, the decision's binding row stays until the
  document's next rebuild. If it is then the pair's only row, a later live
  mention of the name replays its entity, and that replay keeps the entity
  through later rebuilds; the row also counts toward the hub guard. No
  entity is created and the pair still has one. Closing it needs the unmerge
  ordered against each document's lineage lock, which the global lock order
  (lineage row before identity epoch) does not allow as unmerge is built.
