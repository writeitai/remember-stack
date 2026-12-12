# Stored entity survivors — binding design

*Accepted 2026-12-11 with
[D181](../../decisions.md#d181-entity-survivors-are-stored-at-write-time),
under [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment)
([read performance design](read_performance_design.md)). Analysis and the
alternatives considered: [indexed entity membership](../analysis/indexed_current_entity_membership.md).
Delivery order: [read performance plan, step 3](../plans/read_performance.md#step-3--fixes).
This design does not claim that any part of it ships; the code and its tests
say what does.*

> **[D182](../../decisions.md#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) amendment (2026-12-11).** One database holds one
> deployment and its data rows carry no `deployment_id`. `entity_survivors`
> has no `deployment_id` column, its keys and foreign keys name only the
> entity columns, the four functions drop their `deployment_id` argument, and
> `v_memory_entity_survivor` has no `deployment_id` column. The text below
> reads that way.

## 1. Purpose

An entity merge never rewrites stored IDs (D21). When entity A is merged into
B, A's row gets a redirect, `entities.merged_into = B`, and every mention,
fact and evidence row that was written against A keeps saying A. If B is later
merged into C, B's row redirects to C and A's row still points to B. The
entity a reader should see for A is the end of the chain, C: its **survivor**.

Reads need the survivor in two directions:

- **Forward**, from a stored ID to its survivor: every `memory_v1` row that
  shows a fact's subject, a mention's entity or a relation's endpoints shows
  the survivor, not the stored ID.
- **Reverse**, from a survivor to every ID merged into it: "the observations
  about C" must include the observations stored against A and B.

Before this design, reads found survivors by walking redirect chains at read
time. This document calls that the **pre-D181 baseline**:

- the private view `v_memory_entity_survivor` computed each row's survivor
  with a recursive walk, one indexed lookup per redirect;
- three reverse walks started at a requested survivor and followed the
  redirect index backwards: scoped retrieval's `SURVIVOR_SCOPE_BODY`, the
  member set in `entity_mentions_ctes`, and the provenance check of
  `memory_v1.entities_current`;
- the graph node view `rememberstack_graph_internal.entities_live` built its
  own recursive survivor closure over the deployment.

Under [D180 rule 0](read_performance_design.md#3-rule-0--growth-reasoning-is-enough-to-act)
this is a defect now, without waiting for a measured miss:

- A filter on a survivor column cannot use an index. To answer "which
  observations in `memory_v1` have subject C", PostgreSQL has to compute the
  survivor of every observation's stored subject and then compare it with C,
  because no index holds the result of a walk. That work grows with the
  number of observations in the deployment, whatever the page size. This is
  one of the shapes behind the console's entity detail timeout (Board T3
  `c62a80c2`). The engine's own one-hop graph guard has it too: it selects
  `v_memory_entity_survivor` rows whose `survivor_entity_id` is the anchor,
  which the walk can only answer by walking every entity of the deployment.
- Even where a page is selected by other means, every row on it pays a
  recursive walk whose length grows as merges accumulate on a hub
  ([rule 1.3](read_performance_design.md#4-rule-1--work-proportional-to-the-page-not-to-the-deployment)).

The fix, as D180 §5 prescribes: store each merged entity's survivor at write
time, keep it exact in the same transaction as every redirect change, read it
by index, prove it equal to the walk, and reconcile it on a schedule. Storing
survivors removes the walks; it does not by itself bound every read of a
large merge group (§7.3).

## 2. Terms

- **Redirect** — the `merged_into` value of an entity row. Redirects are the
  authority: they decide which entity survives. The engine changes them only
  in a merge, an un-merge or a forget sweep (§5.2).
- **Chain** — the sequence of redirects from an entity to the first entity
  without one. In A → B → C, A's chain is A, B, C.
- **Terminal** — the entity at the end of a chain: `merged_into IS NULL`. A
  terminal is usually active, but a forget sweep can retire an interior entity
  and clear its redirect, so a retired entity can be a terminal (§5.2).
- **Survivor** — an entity's terminal; a terminal is its own survivor. This is
  exactly what `v_memory_entity_survivor` returned in the baseline, including
  a retired terminal. Whether a survivor is visible is a separate check
  (`memory_v1.entities_current`, D163), unchanged by this design.
- **Member** — an entity that has a redirect and whose chain ends in a
  terminal. A cycle (A → B → A) has no terminal, so its entities are not
  members of anything and have no survivor. The foreign key on
  `merged_into` already makes dangling redirects impossible; cycles are excluded by the merge code but are still handled,
  because the walk handles them.
- **Group of T** — a terminal T and its members.
- **Subtree of X** — X and every entity whose chain passes through X. When
  X's redirect changes, exactly the subtree of X changes survivor.

## 3. The stored mapping

### 3.1 Table

A private table `entity_survivors` in the engine's base schema, one row per
entity whose chain reaches a terminal:

| Column | Meaning |
|---|---|
| `member_entity_id` | the entity: a member, or a terminal standing for itself |
| `terminal_entity_id` | its terminal; for a terminal, the entity itself |

- Primary key `(member_entity_id)`: the forward lookup.
- Index `(terminal_entity_id, member_entity_id)`: the reverse
  lookup, "C and every member of C", as one index range.
- Both entity columns have foreign keys to `entities (entity_id)`, so a row
  can never name a missing entity. The engine never deletes entities (forget
  retires them), so the keys never block its writes. Both keys cascade, so
  cleanup that deletes entities outside the engine takes their rows with
  them, in whatever order one statement removes a terminal and its members
  (an entity that others still redirect into cannot be deleted anyway).

The table is **dense**: every terminal has a row naming itself, and every
member a row naming its terminal; only an entity whose chain enters a
redirect cycle has no row. Example: after A → B and B → C, the table holds (A, C), (B, C) and
(C, C). The view that readers use is then the table itself (§7.1), which
PostgreSQL can probe by key from any join. Storing only members would save
the terminals' rows but would need a view that adds the terminals from
`entities`, and PostgreSQL cannot probe such a view from a join (§13).

The maintenance stays bounded (D180 §5.1): creating an entity writes its own
row, and a merge rewrites only the rows of the absorbed side. A survivor
column on every entity row was considered and rejected (§13).

### 3.2 Contract

For every entity E, at every committed state:

- if E's chain reaches a terminal T, there is exactly one row (E, T); when E
  has no redirect, T is E;
- if E's chain has no terminal (a cycle), there is no row for E.

This is the same function as the baseline's recursive walk in
`v_memory_entity_survivor`: the table holds exactly the walk's rows. The walk
is kept as the oracle in the tests (§9).

## 4. One derivation

Private SQL functions hold the only code that computes survivors. The
triggers, the backfill and the reconciliation all call them, so there is one
derivation to review and test.

- `entity_survivor_terminal(entity_id)` follows the chain from
  the authority (`entities.merged_into`, by primary key) and returns the
  terminal, or NULL when the chain revisits an entity or reaches a missing
  row. Its cost is the chain length. It never reads `entity_survivors`, so it
  is correct even while the table is incomplete. It is `STABLE`, so inside
  another statement it reads that statement's snapshot.
- `refresh_entity_survivors(entity_id)` recomputes the subtree
  of one entity X: it finds the subtree by walking the redirect index
  backwards from X (`ix_entities_redirect`), computes X's terminal with the
  function above (every entity in the subtree shares it), and then writes
  only what changed: it inserts or updates the row of every subtree entity,
  or, when the chain has no terminal (a cycle), deletes them.
- `entity_survivors_expected(after_id, last_id)` lists the
  rows the contract requires for the entity IDs in one keyset range, from the
  authority. It is `STABLE`.
- `reconcile_entity_survivors(after_id, batch_size)` checks
  one keyset batch of entity IDs against the authority and repairs it (§8).
  The migration's backfill (§10) and the scheduled reconciliation call it.

## 5. Maintenance in the redirect's own transaction

### 5.1 Triggers

Two row triggers on `entities` call `refresh_entity_survivors` for the
changed row:

- `AFTER UPDATE OF merged_into ... WHEN (OLD.merged_into IS DISTINCT FROM NEW.merged_into)`;
- `AFTER INSERT`, for every new entity, which needs its own row. The engine
  creates entities without a redirect; tests and fixtures also insert
  merged ones.

A trigger runs inside the transaction of the statement that fired it, so the
redirect and the mapping commit or roll back together (D180 §5.2.1). Every
reader therefore sees either the old redirects with the old rows or the new
redirects with the new rows. Because the database runs the triggers, the
mapping stays exact whatever release writes the redirect, including the
previous release during an online upgrade (D160).

Nothing else fires them. Renaming an entity, refreshing its profile or
counts, or changing its status without changing its redirect leaves the
mapping as it is: none of those change any survivor. The
triggers never write mentions, facts, evidence, timestamps or any keyed input,
so paid-work reuse (`CLAUDE.md` Rule 4) is unaffected.

`AFTER` row triggers run when their statement has finished. The trigger
function and `refresh_entity_survivors` are `VOLATILE`, so each statement
inside them takes a new snapshot, which includes every change the firing
statement made. A statement that changes several redirects therefore
recomputes each changed subtree from the final redirects; the order in which
the triggers run cannot change the result, because every trigger computes
each member's terminal from the same final state.

**Redirects are written at `READ COMMITTED`.** Only at that level does a new
snapshot also include what other transactions committed before it, which the
concurrency argument of §6 and the backfill of §10 rely on: at `REPEATABLE
READ` a writer could keep a snapshot taken before a backfill batch or another
sweep committed, and miss rows it must change. Merges and un-merges already
force `READ COMMITTED`; this design makes forget's sweep force it too. The
previous release's sweep uses the engine's default level, which is `READ
COMMITTED` in every supported deployment: neither the self-host profile nor
the managed cloud sets another. The trigger function enforces the rule: at
any other level it raises an error naming D181, so a misconfigured writer
fails and rolls back instead of writing a stale row. A new entity without a
redirect is exempt: its row names itself, and no other transaction can see
the entity yet to redirect into it, so it is created the same way at any
level.

### 5.2 What each writer changes

**Merge** (`apply_merge`, under the identity epoch held exclusive). The
absorbed root R gets a redirect to the survivor S. The trigger maps R and
every member of R's old group to S's terminal. S's group is untouched.
Example: R had members P and Q; the merge updates (R, R), (P, R) and (Q, R)
to (R, S), (P, S) and (Q, S). Three rows, whatever the deployment's size.

**Un-merge** (`unmerge`, under the identity epoch held exclusive). The
absorbed entity R gets its redirect cleared. The trigger maps R and its
remaining subtree to R. Only that subtree changes; every other merge of the
group stays. In A → B → C, undoing B → C makes A follow B (rows (A, C) and
(B, C) become (A, B) and (B, B)) while C keeps its other members. Undoing
A → B instead turns only (A, C) into (A, A). The mention restoration
from the event snapshot is unchanged.

**Forget** (the D159 sweep, under the identity epoch held shared). Retiring an
exclusive entity clears its redirect. If that entity is interior, its
remaining subtree now ends at it, a retired terminal, exactly as the walk
resolves it. The trigger points the retired entity and its subtree at it. When one sweep statement retires several entities on one
chain, each trigger reads the final redirects (§5.1), so the nested cuts
together leave every subtree mapped to its own new terminal.

No other engine code writes `merged_into`. Writing a redirect by any other
means is unsupported (§6.4).

### 5.3 Cost

One redirect change rewrites at most the rows of the subtree that moved, plus
one lookup per redirect on the new chain. That is bounded by the merge group,
never by the deployment. A merge that absorbs a group of `m` members rewrites
`m + 1` rows; an un-merge or a forget cut rewrites the detached subtree;
creating an entity writes one row. These
are starting expectations; the implementation measures the identity-epoch
hold time of merge, un-merge and forget before and after, at the largest
group the synthetic dataset holds, and records it with the read numbers.

## 6. Concurrency and lock order

### 6.1 Who can change redirects at the same time

Only merges set a redirect, and merges and un-merges hold the deployment's
identity epoch exclusive, so no other redirect change runs beside them.
Forget sweeps hold the epoch shared, so two sweeps of different documents
can run together; a sweep only ever clears redirects (retiring an entity sets
its `merged_into` to NULL).

### 6.2 The hazard

Take A → B → C → D. Sweep 1 clears B's redirect; sweep 2, at the same time,
clears C's. Sweep 2's trigger reads C's subtree. If it reads before sweep 1
commits, it still sees B → C, maps A and B to C and commits after sweep 1,
overwriting sweep 1's correct (A, B) with (A, C) and recreating a row for the
now-terminal B. Two triggers must not read and write overlapping subtrees at
the same time.

### 6.3 The rule, and why the existing locks already meet it

**A transaction that changes an entity's redirect holds, from before the
change until it commits, the row lock of every entity on that entity's chain
as it was before the change.** Two redirect changes whose subtrees overlap
always lie on one chain: one entity is in the other's subtree, so the other is
on its chain. Under the rule both transactions lock that upper entity, so they
run one after the other, and the second one's triggers start after the first
commits and, at `READ COMMITTED` (§5.1), read its result.

- **Merges and un-merges** meet the rule through the exclusive epoch: no other
  redirect changes while they run.
- **Forget sweeps** meet it with their existing ordered lock pass
  (`_LOCK_ENTITIES`, D166 §12), unchanged by this design. Before the sweep's
  first update, that pass locks the entities the document resolved
  (`_RESOLVED_ENTITIES`: every entity named by a resolution decision on one of
  the document's mentions) and walks upward from them through `merged_into`,
  locking every entity on their chains. A sweep clears only the redirects of
  the entities it retires, its exclusive entities, and every exclusive entity
  is a resolved one: `_EXCLUSIVE_ENTITIES` keeps only entities named by a
  decision on one of the document's mentions. Both queries read the same
  mentions and decisions, because nothing can add one during the sweep: the
  forget request tombstoned the document in the transaction that created the
  sweep's record, the resolver writes a decision only after locking its
  document as live (`_resolution_transaction`), and un-merge, the only other
  writer of decisions, needs the epoch exclusive. So every redirect a sweep
  clears has its old chain locked from the lock pass to commit. A chain
  cannot change between the lock pass and the update, because merges are
  excluded and another sweep would need one of the locked rows.

The previous release runs the same sweep and the same lock pass, so it meets
the rule too, and its writes go through the same triggers (§5.1). The rule
therefore holds for every release that can write while the migration and the
switch run. A change to the lock pass, or to how
a sweep chooses the entities it retires, must keep the rule; a test checks it
(§9).

The triggers take no lock on `entities`. They write `entity_survivors` rows;
the rows' foreign-key checks take `FOR KEY SHARE` on entity rows, which
merges and sweeps do not block because they lock entity rows
`FOR NO KEY UPDATE`. The D166 §12 lock order is unchanged: a trigger writes
mapping rows after its transaction's entity locks, and nothing else writes
mapping rows outside the identity epoch.

### 6.4 Writes outside the engine

Only the engine writes redirects. Setting a redirect by direct SQL, a partial
restore or an import that bypasses the engine is unsupported: it can break
the rule above, for example two direct writes of A → B and B → C at the same
time. The triggers still run for such writes, and the reconciliation (§8)
reports and repairs whatever drift results; until it runs, reads may be
wrong. A full restore with the database's own tools (D75) is supported
(§10.3).

## 7. How reads use it

### 7.1 The survivor view

`v_memory_entity_survivor` keeps its name, columns, types, owner and grants,
and its definition becomes:

```sql
SELECT s.member_entity_id AS entity_id,
       s.terminal_entity_id AS survivor_entity_id
FROM entity_survivors AS s;
```

For a deployment whose mapping is exact the view returns exactly the rows
the walk returned.

Why this shape: a view over one table with no condition is merged into the
query that reads it, so every condition and join key on its columns reaches
the table's indexes. A lookup or a join by entity ID is one primary-key
probe, as the walk's first step was; a lookup by survivor ID is one range of
the terminal index. Joins from a fact or a mention to the view become
parameterized index probes per row instead of a recursive walk. The view's helper-level
privileges are unchanged; its owner reads the new table exactly as it reads
`entities`.

Every reader of the view changes behavior without changing text:
`v_graph_survivor`, every `memory_v1` view that resolves an entity, the D163
endpoint lookups and visible-fact checks, the graph SQL, the query engine's
survivor checks and the quarantine report.

### 7.2 Reverse member lookups

The baseline's reverse walks read the same view by survivor instead:

- `SURVIVOR_SCOPE_BODY` (browse lookups, P1 scoped search and its budgets)
  selects the view's rows whose `survivor_entity_id` is a requested ID.
- The member set in `entity_mentions_ctes` selects the view's rows whose
  survivor is a requested, visible entity.
- `memory_v1.entities_current` changes only how it finds a terminal's
  members: they are the view's rows whose survivor is that terminal, with
  the terminal itself checked first, as the walk's seed was, so a terminal
  with its own provenance never waits on its group. What makes a member's
  provenance count is unchanged (for example, a mention in
  a superseded version of a live lineage still makes its survivor visible),
  and so are the counts.

All three keep their seeds and results: a requested terminal brings itself
and its members; a requested ID that has a redirect brings nothing, because
the walks seeded only entities without a redirect and the view gives such an
ID no group. The graph node view's survivor map
(`rememberstack_graph_internal.entities_live`) reads the view instead of its
own recursive closure. The graph catalog repair (`ensure_graph_catalog`)
replays the graph node view from a single definition that matches the schema,
so a repair after this design restores the stored-mapping version, and its
check reports a graph node view that does not read
`v_memory_entity_survivor` while the stored mapping exists. The repair keys
on the table's existence rather than on the migration revision: the new
node view reads survivors only through `v_memory_entity_survivor`, which
returns the walk's rows until the third revision switches it (§10.1), so
the new node view is correct on either side of the switch.

Write paths keep walking `merged_into` directly: `apply_merge` resolving the
proposed survivor, forget's lock pass and its exclusive-entity check, and
identity convergence. They run under the identity epoch and must read the
authority itself, not a value derived from it.

### 7.3 What this bounds, and what remains

This design removes every read-time redirect walk. Survivor resolution then
costs one primary-key probe per row in the forward direction, and one index
range over the group in the reverse direction. It does not make every read of an entity proportional to the
page: facts and mentions keep their stored IDs (D21), so a read of one group
still visits each member, and some reads grow for reasons outside survivor
resolution. Two growth axes matter: the deployment's size with the group read
held fixed, and the size of that group: its members and everything recorded
about them, that is their facts, their mentions and the documents that
mention them.

| Read pattern | Grows with the deployment, group fixed | Grows with the group | Why it still grows |
|---|---|---|---|
| Endpoint resolution for a page of facts, mentions or graph edges: the survivor probe alone (every `memory_v1` view, the D163 endpoint lookups) | no | no | — |
| Endpoint visibility for that page: the separate `entities_current` check of each endpoint survivor (D163) | no | yes, with each endpoint's group, at worst | it is the membership row below, run for each endpoint: an endpoint's members without provenance are probed until one qualifies, so a fixed fact reads more as the other endpoint's group grows |
| Browse lookup by entity, and `memory_v1` fact views filtered by a survivor (console entity detail) | no | yes | every member's facts are probed and the whole group's candidates are ordered before the page limit |
| P1 scoped search budgets and nomination | no | yes | the member set is built in full before the fact limit applies |
| Entity-scoped claims and sources retrieval (`claims_and_sources_context` with an entity: P1 testimony nomination and its mention budget) | no | yes | every member's resolved mentions are checked for current content before the mention budget applies, so members whose mentions are not current are read without filling the budget |
| One-hop graph guard | no | yes | candidates are ordered before the evidence gate and the `budget + 1` limit |
| `entities_current` membership of a requested entity, counts not selected | no | yes, at worst | members without provenance are probed until one qualifies |
| `entity_aliases_current` filtered by a survivor (an entity's names) | not in what it must read, but a larger deployment can lead the planner to repeat the membership check once per alias of the group, and the measured work then grows | yes | the group's aliases are sorted before the page limit, and a plan that repeats the membership check per alias does members × membership work |
| `entities_current` counts (`live_mention_count`, `live_document_count`) of a requested entity | yes | yes | the counts aggregate `entity_document_mentions` at read time, which reads the mention view in the next row |
| Mentions filtered by survivor (`v_memory_mention_current_content`, and `entity_document_mentions` over it) | yes | yes | the survivor is resolved per mention behind an `OFFSET 0` fence, so the filter cannot drive the read |
| Graph node view (`rememberstack_graph_internal.entities_live`) | yes | — | it materializes the deployment's provenance on each expansion |

Before this design every pattern above resolved survivors by walking
redirects. Some walks started from the requested entities, as in the
endpoint lookups, the membership checks and the scopes built from one
survivor, and grew with the group only. Others walked the deployment and
grew with it, and that walk's cost hid most of the group's own. A pattern
marked here as growing with the deployment grew with it before as well. A
pattern marked as growing only with the group does not walk the deployment
now, but it grows with the group, in some cases faster than before, when
the walk's cost did not depend on the group. Where the walk was already
cheap, a read can also
cost somewhat more than before: each endpoint or member is probed in the
mapping and then in `entities`. A check that probes members until one has
provenance visits them in member-ID order, which can reach the qualifying
member later than the walk's order did. §9 says how the implementation
measures both axes before and after. The counts of `entities_current`
are computed only when a read selects them: the view joins them with a
`LEFT JOIN LATERAL` that PostgreSQL removes when no count column is used, so
the membership row and the counts row are separate patterns. Those that fail
D180's gates are carried under its known-violations rules
([D180 §8.5](read_performance_design.md#85-known-violations)): the first
baseline lists them, each with a Board ticket, and each is fixed by separate
read-shape work. Bounding a page of one group's facts needs an index that
holds both the survivor and the page order, which this design does not
choose (§13).

### 7.4 Snapshots and contracts

The mapping and the redirects commit together, so any snapshot taken after
the backfill sees them in agreement, and no reader carries a fallback path.
A snapshot taken before the backfill finished would not: PostgreSQL expands a
view from the catalog as it is when the query is planned, not as it was when
the snapshot was taken, so a `REPEATABLE READ` transaction that pinned its
snapshot before the backfill and first reads the view after the switch would
see `A`'s redirect but not `A`'s row, and lose `A`. Retrieval pins such a
snapshot before it first touches the view
([bounded reads](../../src/rememberstack/adapters/bounded_postgres_read.py)).
The third revision therefore drains these snapshots before it switches
any view (§10.1). Semantics are unchanged:

- **D21 and reversibility.** Redirects remain the authority and are never
  rewritten by this design; un-merge works as before.
- **D41.** Identity is current state, not time-valid; a statement reads one
  survivor per entity, as before.
- **D48 and D159.** Hiding a document does not touch redirects. The sweep that
  retires an exclusive entity corrects the mapping in its own transaction, so
  a forgotten entity's survivor changes at the same instant as its redirect.
- **D163.** Endpoint visibility through `memory_v1.entities_current` stays a
  separate check, so a retired terminal is still resolved and still hidden.
- **D154.** Cursors, orders and the belief pin are untouched; membership is
  read from the operation's snapshot, as before.
- **Manifest.** Changing the views' definitions rolls `surface_manifest_hash`
  and revalidates saved queries through the existing manifest contract.
  Columns and meaning are unchanged, so this is not a `memory_v2` (D180
  §6).

## 8. Scheduled reconciliation

D180 §5.2.3 requires a scheduled task that recomputes every stored value from
its authority and repairs drift. The survivor mapping is the first stored
value, so this design adds that task for all of them.

**The stage.** A new periodic engine stage, `reconcile_stored_values`, runs
once a day per deployment (a starting cadence), in deterministic daily slots
like corpus verification, so there is no scheduler or timer row and seeding a
slot twice is harmless. Setup seeds the next seven slots, and every run,
before it reconciles anything, seeds the seven slots after its own in a
committed transaction of its own. A run that fails for good, even before it
seeds, therefore leaves at least six seeded runs behind it: the schedule
stops only after seven consecutive runs fail, each failure already an ERROR
from the work ledger, and the next setup restarts it. A run calls each stored
value's reconciler in turn; later stored values add their reconciler to the
same list.

**The survivor reconciler.** It walks all entity IDs of the deployment in
keyset batches (1,000 IDs per batch, a starting value), each batch in its own
`READ COMMITTED` transaction. For each batch, `reconcile_entity_survivors`:

1. compares, in one statement, the stored rows of the batch with
   `entity_survivors_expected` for the batch, in both directions. One
   statement reads one snapshot, and the `STABLE` helpers read that same
   snapshot. Because the mapping and the redirects commit together, the
   comparison never sees a difference that is not real drift;
2. only when they differ, takes the deployment's identity epoch exclusive,
   so no merge, un-merge or sweep runs during the repair;
3. recomputes the batch from the authority in new statements, each with a
   new snapshot taken after the epoch was granted, and writes only the
   differences.

The foreign key means every stored row belongs to an existing entity, so
walking entity IDs covers every row.

**The report.** Each batch that repaired anything logs one ERROR with the
stable code `stored_value_drift` (D158), the value name `entity_survivors`,
the deployment and the number of rows that batch repaired, and never an
entity ID or name. The ERROR is logged before the batch's transaction
commits, so every committed repair has been reported: a crash between the
log and the commit rolls the repair back, and the next run repairs and
reports it again. A report can therefore repeat but is never lost. Drift
means a write path broke the contract or a write was made outside the
engine (§6.4); the repair keeps readers correct and the error makes the
cause visible.

A full reconciliation reads every entity of the deployment. That is
background maintenance in short batches, not a read, and it holds the epoch
only to repair.

## 9. Parity and tests

The baseline's walks are kept, in tests only, as the oracle: the recursive
definition `v_memory_entity_survivor` had before this change, and the
baseline's reverse walk from requested IDs. Tests assert that the view's rows
equal the oracle's, in both directions with `EXCEPT ALL` (which also catches
duplicates), and that the table equals the contract of §3.2, after each of:

- merges building chains of several depths, and a merge into a group's
  interior member (resolved to its terminal by `apply_merge`);
- un-merges of the newest, an interior and a sibling merge;
- forget sweeps that retire a leaf, an interior entity with surviving
  descendants (a retired terminal), and several entities on one chain in one
  statement;
- a rolled-back merge and a rolled-back sweep;
- a cycle written by direct SQL, standing in for corrupt data;
- several independent chains in one deployment.

Reverse lookups are checked for three kinds of requested ID: a retired
terminal, a merged-away ID and a terminal that `entities_current` hides.
The terminal-only seed of `SURVIVOR_SCOPE_BODY` is compared with the
baseline's reverse walk. The production `entity_mentions_ctes` runs over
current content, with each ID alone and all together beside visible
terminals with and without merged members, and must return exactly the
visible groups' current mentions; its retired terminal has a member with a
current mention. A merged-away ID brings nothing for either seed; the other
two bring their group for the terminal-only seed and nothing for the
visibility-qualified one.

Because every other view and statement reads survivors only through
`v_memory_entity_survivor` and the reverse lookups of §7.2, view parity follows
from the helper's parity; the existing `memory_v1`, D48 deletion-matrix,
D163, graph and P1 tests run unchanged against the new helper and must pass.

**Concurrency.** Two real forget sweeps whose entities lie on one chain run
in both orders, the second waiting on the first's entity rows, and a merge
races a sweep; the table must equal the oracle after both commit. A test checks the rule of §6.3 directly: for sweeps over fixtures
with chains, every entity the sweep retires has its whole chain in the set
the lock pass locks. Sweeps also run during the backfill and across the view
switch, since the previous release's sweep is the same code: in particular a
sweep that starts before a backfill batch commits and clears a redirect in
that batch after it commits, and the table must equal the oracle after the
migration. A redirect written at `REPEATABLE READ` is refused by the trigger,
while an entity created without a redirect at that level gets its own row,
which commits or rolls back with the entity. A cycle fixture includes an
entity whose chain enters the cycle (C → A → B → A).
A two-session test holds a `REPEATABLE READ` snapshot taken before the third
revision starts: the revision waits for it and, with a short lock timeout,
fails with the lock-timeout error and switches nothing; once that
transaction ends, the revision switches, and a new `REPEATABLE READ` reader
sees every merged member through the view.

**Reconciliation.** Tests corrupt rows directly (a wrong terminal, a missing
row, an extra row for an entity in a cycle, a terminal not naming itself),
run the reconciler, and check the
repair and one `stored_value_drift` record per repaired batch. A run seeds
the slots after its own before it reconciles, so a run that fails while
reconciling still leaves them, and a failure between a
batch's report and its commit leaves the drift to be repaired and reported
again.

**Migration.** Tests upgrade a populated database (the table equals the
oracle afterwards), resume a backfill interrupted after its first batch
committed, downgrade to the previous release's revision from that state (the relations,
functions, triggers, view definitions and grants then equal the previous
release's, which is everything D152's guard and reader check; only the two
unused enum labels of §8 remain; nothing else of D181
remains), hold a `REPEATABLE READ` snapshot taken before the backfill's
last batch commits and check that the walks stay in use until it ends,
interrupt a downgrade between its view restorations (the same state an
upgrade interrupted between switches leaves) and then both rerun the upgrade
and finish the downgrade from the backfill's stamp, measure how long
a backfill batch holds the epoch on a deep chain, check that the graph
catalog repair
restores the new graph node view, and downgrade. The migration alone leaves
the published manifest hash unchanged; `setup` publishes the new one. The
D152 allocation guard and catalog reader of the new head refuse the
earlier D181 stamps and the previous release's, and capture works once they are
installed at the new head. `ops inspect`
reports the new stage after setup seeds it, and after a downgrade to the
previous release's revision no row of the stage remains, so the previous
release's report reads only stages it knows.

**Synthetic parity and work.** As D180 §5.2 requires of a migration that
introduces a stored value, the implementation proves on the synthetic
datasets of D180 §8.2 that every view that reads survivors returns the same
rows before and after the migration. It measures, before and after, in D180's
unit of work (shared buffers hit plus read):

- each read pattern of §7.3 at two deployment sizes ten times apart with the
  measured group fixed, and at two group sizes ten times apart (more members,
  and more facts and mentions per group) with the page size fixed, including
  a keyed `entities_current` read with and without its counts, a page
  of one fixed fact whose other endpoint's group grows, and entity-scoped
  claims and sources retrieval for a group whose added members contribute
  no current mention. The table of
  §7.3 states the expected outcome on each axis; the measurements confirm it.
  After the migration every pattern meets D180's growth gate (D180 §8.4),
  except those §7.3 lists as remaining. The measurements include a key
  lookup of an unmerged entity, the D163 endpoint lookup of an unmerged
  endpoint and a page of one fact, which now read the mapping's primary key
  instead of the entity's, and state any difference from before. Every pattern that fails D180's gates
  is listed in the first baseline with a Board ticket (D180 §8.5).

The implementation pull request measured both axes at PR size (about 900
and 9,000 documents) with the smallest local synthetic setup, because
D180's harness was not yet on `main`. The parity and gate runs on D180's
reference datasets are left to that harness's first baseline.

## 10. Installing it

### 10.1 Migrations

Three migration revisions install it while the previous release keeps
serving (D160, D161). The first two build and fill the mapping; no reader
uses it yet:

1. **Objects.** The first revision, in one transaction with its stamp: the
   stage and target labels of §8, the table, its indexes and keys, an
   explicit `SELECT` grant on the table to the view owner (the original bulk
   grant covered only the tables that existed when it ran), the functions,
   and the two triggers. It commits whole or not at all. From the moment it
   commits, every redirect change maintains its own subtree from the
   authority, even though other rows are still missing.
2. **Backfill.** The second revision:
   `reconcile_entity_survivors` runs over all entity IDs in keyset batches,
   each its own transaction. Each batch that has rows to write holds the
   deployment's identity epoch exclusive while it writes, as a merge does,
   so a merge, un-merge, sweep or entity resolution waits for at most one
   short batch, as it would for a merge; readers never wait. A batch's work
   is its entities' redirect chains, so a deep chain lengthens it; tests
   measure the hold on one (§9). When the last
   batch commits, every entity has been written either by its batch or, if
   it was created or its redirect changed after its batch, by a trigger that
   computed it from the authority, so the table is complete.

The third revision switches the readers:

3. **Drain.** It reads the next transaction ID when it starts, after the
   backfill's last commit: a snapshot that may lack a backfill row has an
   xmin before that cutoff. It then runs `VACUUM (FREEZE)` on the one-row
   `alembic_version` table until the table's `relfrozenxid` reaches the
   cutoff. An aggressive vacuum stores as `relfrozenxid` the oldest xmin or
   running transaction ID that any session of the database, or any
   replication slot, still holds, which PostgreSQL computes under
   `ProcArrayLock`. A session importing a snapshot takes that lock
   exclusively while it checks that the exporter still holds the snapshot
   and installs its own xmin (PostgreSQL 18.7 and later). So a snapshot
   handed from one session to another while the vacuum looks is seen in one
   of them. Once the horizon reaches the cutoff, no session holds an older
   snapshot and none is left to export one. This covers every session,
   including logins whose activity PostgreSQL hides from the migrating role,
   such as the query role's SQL sandbox sessions. The rule is conservative:
   - a write transaction anywhere on the server that was running at the
     cutoff holds back the xmin of the snapshots taken while it runs, so the
     drain also waits for it to end and for those snapshots;
   - a standby that reports its oldest snapshot through a replication slot
     (`hot_standby_feedback`) is waited for too, which its own readers need.

   The migrating role needs `MAINTAIN` on `alembic_version`, which its owner
   has, and the server must be PostgreSQL 18.7 or later, whose snapshot
   import takes the lock exclusively (the engine's image is); otherwise the
   revision stops with an error that says so. A `READ
   COMMITTED` transaction holds no snapshot between statements and takes a
   new one for its next.
4. **Switch.** `v_memory_entity_survivor`, `memory_v1.entities_current` and
   the graph node view change to read the stored mapping, each in its own
   transaction: replacing a view and a view that depends on it in one
   transaction can deadlock with a reader that holds one and waits for the
   other, the lesson of D163's migration
   ([shared retrieval eligibility §6.1](shared_retrieval_eligibility_design.md#61-d163-migration)).

The reverse lookups in engine SQL are not views; the incoming release uses
them after the migration, and the previous release's walks over `entities`
stay correct because the redirects remain the authority.

### 10.2 Lock budget, interruption and downgrade

The migration keeps D161's lock budget: every lock wait, including a batch's
wait for the identity epoch and the drain, has the runner's three-second
timeout. A batch or a drain that times out fails its revision with the
lock-timeout error (`55P03`), and the runner's retry (D161) reruns it from
the last stamped revision. The first revision either committed with its
stamp or left nothing. In the second, the backfill resumes, because a batch
that already matches the authority is only read, without the epoch. In the
third, the drain starts again; a view it already switched is switched again by the same `CREATE OR
REPLACE`. If the retries run out, the upgrade
stops with that revision unstamped and can be run again; a transaction that
holds a snapshot for longer than the retries last, such as a logical dump,
must end first.

Until the third revision's first switch, every reader uses the walk; a
partly switched state, stamped at the backfill, is correct too, because
every switched view reads a complete mapping. The backfill's stamp
therefore allows any mix of switched views, and the head's stamp means all
three are switched. The third revision's downgrade only moves the stamp
back: restoring views there, each in its own transaction, could stop
between commits with the head's stamp still in place, and a later
`upgrade head` would skip the partly restored schema. The backfill's and
the first revision's downgrades first restore all three walk definitions,
dependents first, each view in its own transaction, so a downgrade to the
previous release leaves no view reading the mapping, and one interrupted
between those commits stays at the backfill's stamp, from which a rerun of
either command finishes it. The backfill's downgrade changes nothing else,
since the first revision's triggers keep the table exact. The first revision's
downgrade then deletes the stage's runs and drops the triggers, the
functions and the table, so a downgrade from an interrupted backfill leaves
the previous release's views and D152 inventory. Only the stage and target
labels stay, because PostgreSQL cannot drop an enum label without
rebuilding its type; no row uses them.

**The handoff.** As for D163
([shared retrieval eligibility §6.1](shared_retrieval_eligibility_design.md#61-d163-migration)),
the incoming release's `alembic upgrade head` runs while the previous release
serves, and the previous manifest hash stays authoritative through every DDL
commit. Once the schema is at the new head, drain the previous release's
readers, then run the incoming release's `setup`: it publishes the new hash,
moving active saved-query versions to `pending_revalidation` in the same
transaction, and seeds the stage. To go back, stop the incoming release's
API and workers, so no reader of the new hash remains and no process seeds
the stage again, then run `alembic downgrade` to the previous release's head
with the incoming release (`p9_76_0097` undoes D181 alone; a previous
release that predates `p9_76_0097` needs its own head, `p9_75_0096` for
0.22.31), then the previous release's `setup` before its API serves; that
setup republishes the previous hash.

**The previous release.** During the rolling upgrade, the previous release's
processes keep working: their writes keep the mapping exact through the
triggers (§6.3), their reads use the views, which return the same rows, and
their workers never claim the new stage. One exception remains, as it did for
D165's new stage ([object store design §6.5](object_store_unavailable_design.md#65-stated-limits)):
a previous-release `ops inspect`, which lists every route, fails on the new
stage label once setup has seeded it, until that process is replaced. The
release notes say so. Returning to the previous release afterwards means
running this release's downgrade first: the previous release's setup cannot
start on a schema revision it does not know, and the downgrade deletes the
stage's runs, so its report reads only stages it knows.

### 10.3 Restore and inventory

A database restored whole with its native tools (D75) restores the table with
the same snapshot as `entities`, and `pg_restore` creates triggers after
loading data, so a restored database is consistent. Partial restores are
unsupported (§6.4).

The table is added to the engine's native storage inventory
(`catalog_contract.py`) and to D152's capture profile as a projection, is
private to the engine and gets no query-role or graph-role grant. D152
captures follow D163's handoff: pause new captures and drain in-flight ones
before running Alembic in either direction, and keep capture paused through
any retries. The installed allocation guard refuses a capture once the first
revision has changed the table inventory. After
the target head commits, install that head's allocation guard and catalog
reader through the existing operator path, then resume with the collector
and profile qualified for that head.

## 11. Failure and recovery

| Situation | Behavior |
|---|---|
| A merge, un-merge or sweep rolls back | The trigger's writes roll back with it; the mapping is at the last committed state. |
| A statement writes a cycle (corrupt data) | The cycle's entities lose their rows, as the walk yields no survivor for them; reconciliation reports nothing, because the table matches the authority. |
| A write path breaks the contract, or a redirect is written outside the engine | The next reconciliation repairs it under the identity epoch and logs `stored_value_drift`; a broken write path is fixed as a bug. Reads may be wrong until then. |
| The migration is interrupted before the third revision's first switch | The interrupted revision stays unstamped and readers keep the walk; a rerun resumes, and a downgrade to the previous release's revision restores the previous views and D152 inventory and leaves only the two unused enum labels. |
| A backfill batch cannot get the epoch within three seconds | The revision fails with the lock-timeout error; the runner retries it (D161) and the rerun resumes. |
| A snapshot older than the drain outlasts it | The third revision fails with the lock-timeout error before switching anything; the runner retries it, and readers keep the walk until it succeeds. |
| The third revision stops after switching some views | Its stamp stays at the backfill and every view is correct; a rerun switches the rest, and a downgrade from that stamp restores the switched views first (§10.2). |
| A downgrade stops between restoring views | Its stamp is the backfill's, as above: a rerun of the downgrade restores the rest, and `upgrade head` switches them all again (§10.2). |
| A reconciliation run fails | Later slots are already seeded; repairs it committed stay, each already reported. |
| A redirect is written at another isolation level than `READ COMMITTED` | The trigger raises and the write rolls back. |
| The previous release runs during the rolling upgrade | Its writes keep the table exact through the triggers (§6.3) and its reads use the views, which return the same rows; its `ops inspect` fails on the new stage label until it is replaced (§10.2). |
| Returning to the previous release | Stop the incoming release's processes, run this release's downgrade, then the previous release's `setup` (§10.2). |
| D152 captures during the migration | Paused and drained before it; the guard and reader of the new head are installed before they resume (§10.3). |

## 12. Costs

- **Reads.** Survivor lookups become index probes in both directions, and no
  read walks redirects. Reads of one group still grow with the group, and two
  reads still grow with the deployment for other reasons (§7.3).
- **Writes.** A merge, un-merge or forget cut rewrites the moved subtree's
  rows in its own transaction, and creating an entity writes its own row
  (§5.3). Nothing else pays.
- **Storage.** One narrow row per entity and two indexes over them, about
  200 bytes per entity in all.
- **Maintenance.** A daily reconciliation that reads every entity in short
  batches.

## 13. Alternatives

The analysis compares them in detail. In short:

- **Keep the walk.** Rejected: rule 0 makes a survivor filter that cannot use
  an index a defect now.
- **Rewrite the queries only.** Checking a relation's second endpoint once per
  distinct candidate, or an index on raw fact endpoints that also carries the
  browse order, reduces constant factors inside particular statements. Neither
  makes a filter on a survivor column indexable, so they do not remove the
  defect.
- **A sparse table of members only, read through a `UNION ALL` with the
  terminals of `entities`.** Rejected after measurement. PostgreSQL merges
  a `UNION ALL` into the reading query only when no branch has a `WHERE`
  condition, and the terminals' branch needs `merged_into IS NULL`. That
  branch stayed a subquery that a join cannot probe by key, so every join
  from a fact or a mention to the view read all the deployment's terminals:
  on the synthetic dataset a page of one fact read 46 buffers with the walk
  and about 1.5 million with that view at 100,000 entities.
- **A survivor column on every entity row.** Every survivor change rewrites
  full entity rows and their indexes, and the maintenance would lock entity
  rows that other writers update.
- **Canonical endpoints on fact rows.** One index range per group instead of
  one probe per member, and the basis of a page order per group, but a merge
  rewrites every fact of the absorbed side; D180 §5.1 prefers bounded
  maintenance. The fix for the first remaining violation of §7.3 may revisit
  it.
- **A materialized view.** Excluded by D180 §5.3: a refresh lags forget.
- **Maintenance in application code instead of triggers.** The previous
  release would write redirects without maintaining the table during an
  online upgrade, which D180's upgrade rule would answer with a second
  release.
- **A wider forget lock.** Unnecessary: the existing lock pass already
  serializes overlapping cuts (§6.3).

## 14. Relationship to other decisions

- **D21** — redirects stay the authority and are never rewritten.
- **D75** — a whole-database restore stays consistent; partial restores are
  unsupported.
- **D160, D161** — the migration adds objects and keeps the previous release
  working; the backfill runs in short transactions within D161's lock budget.
- **D163** — its per-row recursive survivor walk and its member walks are
  replaced by this mapping; evidence-first eligibility and the endpoint
  visibility rule stay.
- **D166** — this design relies on forget's lock pass (§12 of the identity
  convergence design) locking the chains of the entities a sweep retires; the
  pass and the lock order are unchanged. The sweep now forces `READ
  COMMITTED`, as merges and un-merges already do.
- **D180** — this is its first stored value, and it brings the reconciliation
  stage of §5.2.3. Reads that still grow (§7.3) follow its known-violations
  rules (§8.5).
