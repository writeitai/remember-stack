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

> An automatic decision for a (document, canonical name) pair that has
> entities resolves to one of them, creates no entity and leaves the pair's
> entities as they were. An automatic decision gives a pair an entity only
> when the pair has none.

It must hold whatever the timing of concurrent mentions and model answers,
so it has to be enforced where the decision commits, under the lock that
already serializes commits for the name. The owner's constraints: no new
table, queue, lock or setting; no lock held across a model call (D99, D151);
no migration of existing stores; a simple mechanism with stated residuals
rather than added machinery.

Which of several mentions resolved at the same moment makes the first
decision depends on timing; the number of entities does not.

## 5. Alternatives

| | Alternative | Verdict | Why |
|---|---|---|---|
| A | Only make the match path read the bindings again at commit | Rejected as incomplete | Closes the race of §2. A document that reaches several entities another way (an unmerge, decisions written by 0.22.24, a rebuild) still mints once per unsure mention, and a sole entity whose anchor is no longer valid (§6.3) still sends mentions to the cascade, where one mint gives the document a second entity. |
| B | Hold the name's lock, or a per-document lock, across the model call | Rejected | D99 and D151 forbid a lock across provider latency; it makes every mention of a common name wait for one call at a time. |
| C | Mark the pair "being decided" so later mentions wait for the first | Rejected | New state that a crashed worker leaves behind; needs expiry, which is a timing rule. |
| D | A unique constraint on (document, name) | Rejected | An explicit decision may legitimately give a document two entities with one name, and it is a schema change. |
| E | Mint when a document has several entities, as today, and let D166 merge the fragments | Rejected | This is the measured failure: 87 entities for one speaker. |
| F | **Decide every mention from the pair's entities, and commit only against the state the decision was made from** | **Chosen** | One comparison at commit, under the existing lock; no new state. |
| G | F, and also close the life-cycle races of §7 inside the resolver | Rejected | Three review rounds of this design tried it. Refusing recognition for archived or removed testimony needed changes to unarchive, to cycle finalization and to the work ledger, and each closure opened a further case. The races are bounded and are stated as residuals instead. |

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
with no model call. The same holds when the second mention's answer was
unsure: its mint is dropped. The first committer wins; the order of the model
answers does not matter.

This does not bring back the repeated inference that D151 removed. The only
change that drops a match is a change to the entities of the mention's own
document and name, and the attempt that follows needs no model call when the
pair now has one entity. The cost is the model calls of mentions that were
in flight when the pair's entities changed: at the pair's first decision,
bounded by the worker concurrency, and again only if a merge, an unmerge or a
rebuild changes the pair while a mention of the name is being resolved.

### 6.2 Several entities: never a mint

After this change, automatic decisions for live testimony cannot give a pair
a second entity. Several entities for one pair come from explicit decisions
(an unmerge restores an absorbed entity beside the survivor), from decisions
recorded by `resolver-2026.12a`, or from a residual of §7. The rule for that
state:

- Nothing is minted.
- The model is still asked, about the pair's own entities: they are the
  candidates, with their current profile evidence, and the question is the
  ordinary T4 question. The list is the default, then the entities with
  profile evidence, then the rest, cut at the blocking limit but never below
  two, so an entity with evidence is in it whenever one exists. If the model
  confidently matches one of them, that match is committed. A document with
  two people called Jan keeps telling them apart when the evidence allows it.
- Any other answer (unsure, new, below the threshold) commits the pair's
  **default** entity, recorded with the new basis `document_default`.
- The model is asked only when an entity other than the default has profile
  evidence. Otherwise no answer could name another entity, so the default is
  committed in the first transaction without a call.

The pair's entities are the candidates, and not the registry's candidates
for the name, because an answer outside the pair could not be committed:
other candidates only take probability away from the entities that can be.
The registry's bounded list may also not contain the pair's entities. It is
cut at the blocking limit, and it finds an entity through its own aliases,
while a merge moves no alias. `t4_match_accept` was calibrated on bounded
candidate snapshots of several sizes with this question and release; a
snapshot made of the pair's entities is one more.

A default can be wrong: it assigns a mention with no evidence that chose
between the pair's entities. This is the trade D102 made for a second
same-named referent after an anchor: a wrong assignment inside one document
and one name, instead of one new entity per mention. The decision records
confidence 0.0, so an audit that filters by confidence finds every default.

The default is the entity with the most recent valid anchor, "the entity the
document most recently decided with confidence", else the lowest entity id.
The earliest anchor was rejected because an anchor moves: the binding upsert
replaces it with a newer confident decision for the same entity, so
"earliest" would move away from the entity the document has just confirmed.
The oldest entity (D166's merge survivor) would prefer an old survivor over
the entity the document itself decided. The default is read in the
transaction that commits, so it reflects a confident decision that a peer
committed while the model was answering.

### 6.3 One entity: replay does not depend on the anchor

In D167 replay needed exactly one counted row **and** a valid anchor on it: a
current confident match or mint whose claim a live version still carries.
Otherwise the mention took the cascade. With D167's cascade that is a mint
when unsure, the new entity is a second counted row, and the document holds
two entities for the name for good.

That path is ordinary: version 1 of a document mints Caroline in a paragraph
that version 2 rewrites, while other paragraphs that mention her are
unchanged. When version 1 is removed, the rebuild keeps her row (the replays
are still live) but not its anchor (the mint's claim is gone). The next
mention of Caroline would take the cascade.

The invariant leaves no choice: a pair with one entity resolves to it.
Asking the model could only produce an answer that is not allowed. The anchor
keeps two roles: it is the source decision a replay cites, and it orders the
default of §6.2.

Anchor validity also kept a row of withdrawn testimony from authorizing a
replay. Without it, such a row gives its pair an entity like any other; §7
states that as a residual with its bound. Rows written under the old
match-biased contract (`document-t0-v1`) are not counted at all.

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
document, the pair has two entities, and §6.2 applies. Mentions replayed to
the survivor stay with the survivor, as every decision made after a merge
does
([D166 §8.4](../designs/periodic_identity_convergence_design.md#84-explicit-decisions)).
If no mention was replayed meanwhile, the pair has the restored entity alone.

## 7. Residuals

D171 covers automatic recognition. The design states each case below with its
consequence
([entity identity §3.1.2](../designs/entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167));
this section says why each is left.

- **Decisions that race an archive or a version removal, and explicit
  decisions written for withdrawn testimony.** Each such decision
  gives its pair at most one entity that live testimony did not decide, and
  whenever the pair has entities, later mentions replay or choose among them
  and never mint. The measured failure was one entity per mention. Closing
  the races means refusing recognition for withdrawn testimony, which reaches
  into unarchive, cycle finalization and the work ledger (alternative G), and
  ordering unmerge against each document's lineage lock, a change to D166.
- **A match that races a forget of another document.** The sweep can retire
  the entity that the match has just named. The mention then stays on a
  retired entity, which no merge repairs, its row gives the pair no entity,
  and the pair's next mention can make a first decision. This is how the
  forget sweep and recognition share the identity epoch today; D171 does not
  change forget.
- **An explicitly separated pair.** The released resolver does not replay
  when an explicit cannot-link separates the pair's single entity from
  another entity bound to the document and name, and sends the mention to the
  cascade. That stays. The cascade can add one entity, by a match or a mint,
  after which the pair has several entities and §6.2 applies. An explicit
  split is a rare human act and not the measured failure. Making the other entity one of the pair's
  entities instead was tried in review; it needed a rule that does not depend
  on which rows are counted, with further cases behind it.
- **The binding generation.** The pair is read only at `document-t0-v2`. A
  worker that runs while setup or a repair rebuilds the projection decides by
  the cascade, as before. Setup runs both before workers start.

## 8. Identity strings

- `RESOLVER_VERSION` becomes `resolver-2026.12b`: the commit rule and the
  meaning of `document_replay` change, and D151 set the precedent that a
  commit-policy change is a new resolver generation. The registered
  definition (tiers, thresholds, the pinned Jev release, the question
  version) is unchanged, so `t4_match_accept` and its calibration stay valid.
- The `commit_policy` feature of decisions made outside the lock becomes
  `document-pair-v1`, and `recognition_basis` gains `document_default`, which
  does not anchor.
- The binding contract stays `document-t0-v2`: no row's meaning changes, the
  trigger and the upsert are untouched, and there is no migration.
- The LoCoMo protocol stays `RS-LoCoMo-Full-v49` with its `resolver_version`
  pin corrected
  ([LoCoMo §8.2](../designs/locomo_benchmark_design.md#82-d167-recognition-qualification)).
  No Full-v49 result is published and the protocol fingerprint contains the
  pin; a new protocol name would rename some sixty references for a protocol
  that has no result yet.

No reuse boundary of CLAUDE.md Rule 4 is crossed: no extraction, chunking,
embedding or normalizer identity changes, existing decisions stay in force,
and nothing is re-run on an existing store. How often the first mention of a
name in a new document is answered "unsure" is not changed here; it decides
how many fragments D166 has to merge and is measured separately.
