# Read performance: why reads must do work proportional to the page

*Analysis, 2026-12-11. Non-binding. The binding result is
[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment)
and the [read performance design](../designs/read_performance_design.md). The
owner approved the policy on 2026-12-11; this note records the evidence and
the reasoning behind it so that a reader who was not there can check it.*

## 1. The problem in one paragraph

A screen that lists 50 items, or opens one item, should cost about the same
on a deployment with 40 documents as on one with 4 million. Today several
supported reads do not behave like that. They compute a value for **every**
row of a large set (every entity, every observation, every piece of evidence)
before they can pick the 50 rows to show, so their cost grows with the size
of the whole deployment. On the company's own small knowledge base, the
WriteIt Brain (40 documents), some of these reads already hit the engine's
5-second interactive deadline. Each failure has been patched one query at a
time, and the next one appears a few days later. This note explains where
that cost comes from, why patching single queries cannot end it, and what
replaces the patching.

## 2. Evidence

### 2.1 Console screens that time out on 40 documents

The remember.dev console's Memory pages send read-only SQL to the engine's
`POST /query/sql` (the open query space, D87/D98). UMC's Brain checks (suite
A, `web/prod-checks/consoleStatements.ts` in `writeitai/ultimate-memory-cloud`)
run a registry of representative statements the console can build against
the Brain and judge each
against half the 5-second deadline. Three Board tickets in project `remember`
record the failures of 2026-12-11:

| Ticket | Statement | Result |
|---|---|---|
| T2 `c096c716` | observations sorted by mentions or by last update | `statement_timeout` (5,000 ms) in every sample |
| T3 `c62a80c2` | entity detail of the most-mentioned entity | 5,044 ms median, then `statement_timeout` in later runs |
| T4 `7af9a852` | detail of the document with the most claims | 2,238–2,801 ms median, about half the deadline |

The related ticket `10ac24c9` ("Qualify Memory provenance queries and paged
evidence counts at hosted scale") had already asked whether the engine needs
a bounded projection for these counts.

### 2.2 Aggregate counts time out on the same 40 documents

On 2026-12-11 this analysis ran aggregate-only counts against the Brain
through the read-only Brain-checks key (paced, one statement at a time, no
content read). The deployment holds 40 live documents, 2,602 current claims,
5,967 mentions, 1,681 entities and 3,587 facts. Four aggregate statements did not
finish within the 5-second deadline:

| Statement | Outcome |
|---|---|
| `select count(*) from claim_occurrences_live` | `statement_timeout` |
| `select fact_kind, stance, count(*) from fact_claim_evidence_live group by 1, 2` | `statement_timeout` |
| `select fact_kind, count(*) from evidence_lineage group by 1` | `statement_timeout` |
| `select fact_kind, sum(evidence_count_current), … from facts_visible_history group by fact_kind` | `statement_timeout` |
| the same 100 observations' rows in `fact_claim_evidence_live` | 2,618 ms |

The last line matters most: reading the evidence of **100** facts took more
than half the deadline. A deployment with 4,000 facts is not large. A
customer with 100,000 documents will have millions.

### 2.3 Patches every few days

Performance-motivated changes to the query-space views and their private
helpers, with the date each migration was added:

| Date | Change |
|---|---|
| 2026-08-12 | `p9_09_0030`: factor fact evidence into private authorities (D89) |
| 2026-11-06 | `p9_42_0063`, `p9_45_0066`: skip counts nobody selected (D149) |
| 2026-11-12 | `p9_47_0068`, `p9_48_0069`: shared eligibility, constrained provenance (D153) |
| 2026-11-27 | `p9_56_0077`–`p9_58_0079`: evidence-driven fact eligibility, keyed survivor walk (D163) |
| 2026-12-03 | `p9_65_0086`: keyed mention survivor lookup |
| 2026-12-10 | `p9_75_0096`: claim evidence lookup (#816) |
| 2026-12-10 | UMC #1630: rework the console's document detail after a timeout |

At least 22 migrations so far create or replace a `memory_v1` view or one of
its private helpers. Each fix was correct for the plan it addressed, and
some removed a real source of amplification (D163 stopped probing unrelated
chunks for every candidate). None removed the per-row derived values that
make sorted and hub reads grow with the deployment, and none added a check
that would catch the next case before a user does.

## 3. Where the cost comes from

### 3.1 What the views are for

`memory_v1` is the public read surface: 29 PLAIN views (manifest
`src/rememberstack/spine/query_space/memory_v1_manifest.json`), 10 private
helpers the manifest tracks internally, and 15 functions. A deployment-bound
login role can read the public views and call the published functions; its
access to the private helpers is revoked.
Per the [open query space design](../designs/open_query_space_design.md) §1
and §4.2, the views exist for two reasons:

1. **They compile correctness rules once**, so no caller can forget them:
   - D48 fail-closed provenance: deleted or forgotten content never shows;
   - D41 bitemporal `current`: one evaluation instant for world and system time;
   - D54 counting: evidence is counted per distinct document lineage and
     stance, so repetition is not corroboration;
   - entity merges: every read sees the surviving entity, never a merged-away one.
2. **They are a stable, versioned public contract** (`surface_manifest_hash`),
   which customers' own agents query.

They are not the cross-tenant security boundary. Tenancy is physical (D68:
one database or schema per deployment), plus grants, plus pool discipline.
`security_barrier` and row-level security were deliberately not used
(§4.2). But the views are what keeps deleted and forgotten content out of a
caller's reach, so they stay. The question is only how they compute what
they show.

### 3.2 They compute derived values per row, at read time

Concrete examples from the current definitions:

- **`entities_current`** (`p9_48_0069_shared_eligibility.py`, lines 21–133)
  attaches, to every entity, a `LEFT JOIN LATERAL` that sums that entity's
  rows in `entity_document_mentions` (line 49). That view is itself a
  `GROUP BY` over every current mention (`p9_01_0022_memory_v1_query_space.py`,
  line 691). Membership also runs a `WITH RECURSIVE` walk over the entity's
  merge members (line 59) and a chain of six lateral lookups from resolution
  decision to mention, chunk, version and ready reading.
- **`facts_visible_history`** reads `v_memory_fact_source_qualified`
  (same file, lines 263–376). For every relation or observation it resolves
  subject and object survivors through the recursive merge walk
  `v_memory_entity_survivor` (`p9_56_0077_keyed_memory_survivor.py`, line 27),
  checks that some evidence claim is visible, counts supporting and
  contradicting lineages with a `LEFT JOIN LATERAL` over
  `v_memory_evidence_lineage_live` (line 364), and derives `support_state`
  by probing `review_queue` through a JSON field (line 288).
- **Mentions** resolve each mention's survivor through a lateral merge walk
  (`p9_65_0086_key_mention_survivor.py`, line 35).
- Every lineage-derived row joins back to `spine.documents` to check that
  its lineage survives, and current content also to its current version and
  ready representation (the D48 template, open query space §3.3).

Each of these is fine when it runs for a few rows over small inputs. Two
things break that. First, one row's input can itself grow with the
deployment: a hub entity's mention count reads a fixed fraction of all
mentions even on the hub's own detail page. Second, and more often on the
console, a query **sorts or filters on such a value**, which forces the
computation for every candidate row. "Entities by most
mentions" cannot use any index, because the mention count does not exist
until it has been computed. PostgreSQL must compute it for every entity, sort
them all, and then return 50. "Observations by most evidence" must count the
evidence of every observation. The cost of the page is the cost of the whole
deployment.

### 3.3 Read-time pruning helps only when a value is not used

D149 (2026-11-06) made PostgreSQL skip the count aggregates when a query does
not select them (the `LEFT JOIN LATERAL ... ON true` that the planner may
remove). That is a good optimization, but it cannot help a query that sorts
or filters on the count, or shows it on a hub entity's page. D153 and D163
shared and constrained the provenance probes inside one statement. They made
each per-row check cheaper; the number of per-row checks still grows with the
deployment when the query needs a value for every row.

### 3.4 Hubs make "per row" grow too

Some values are attached to one row but aggregate a set that grows with the
deployment:

- the most-mentioned entity in the Brain appears in 10 of the 40 documents
  (25%); in a 100,000-document deployment the same share is 25,000 documents;
- a predicate's relations, or an observation restated in many documents,
  grow the same way.

So "bounded per-row work" cannot mean "one aggregate per row". It has to mean
"work per row that does not grow with the deployment". Counting one
document's own claims is bounded by that document. Counting a hub entity's
mentions is not.

## 4. Why the current stance fails

The working rule so far was "measure first; build only when a real miss
proves it". PR #820, as first proposed ("Evaluate indexed entity
membership for fact lookup"), stated it directly for a stored survivor
mapping: keep the recursive lookup until "a representative profile or
recurring database budget miss implicates membership". It merged instead
as D181, which stores the survivors at write time. D153's design rejects "persistent
activity flags" because "this evidence does not justify that state"
([shared retrieval eligibility §8](../designs/shared_retrieval_eligibility_design.md#8-economics-and-alternatives)).

This stance has three costs:

1. **Users find the failures.** A growth defect does not show on a small
   development store. It shows when a customer's deployment crosses some
   size, on a screen nobody measured.
2. **Every fix is local.** Each patch rewrites one plan. The next sort, filter
   or detail page has the same shape and fails the same way.
3. **It confuses "is it slow today?" with "does it grow?".** The second
   question can be answered from the query's structure before any data
   exists. A sort over a per-row aggregate of an unbounded set grows with the
   deployment, whatever today's timing is.

Scale is a stated requirement, not a guess: `CLAUDE.md` Rule 2 says the
system "targets millions of documents — scale is a *requirement*, not a
someday-goal". Fixing a read whose cost provably grows with the deployment is
therefore fixing a present defect, not building for a hypothetical future.
That is consistent with YAGNI.

Measurement still matters, for two reasons. PostgreSQL's planner can surprise
in both directions: a query that looks linear may use a good index, and one
that looks bounded may not. And a fix needs proof that it worked and stays
working. So measurement confirms the prediction before and after a fix and
guards against regressions. It is not a gate that must pass before anyone is
allowed to act.

## 5. Alternatives

| Alternative | Why it loses |
|---|---|
| Keep patching individual queries | §2.3: a patch every few days and no guard. Every new screen repeats the shape. |
| Raise the 5-second deadline | Hides the growth; the next size step fails again. Also wastes the shared statement budget (§4.3 of the query space design) that other callers need. |
| More read-time pruning (D149 style) | Cannot help a sort, filter or displayed hub value (§3.3). |
| Materialized views refreshed on a schedule | A refresh lag would show a forgotten document's contribution until the next refresh. D48 and D159 require forgotten content to disappear when the hide commits. An incremental refresh is the stored-value design below with less control. |
| A cache in UMC in front of the console | Fixes only the console, not customers' agents, which query the same views. A stale cache entry is the same D48 problem. Rule 3 of `CLAUDE.md` also keeps correctness inside the engine. |
| `security_barrier` or row-level security on the views | Irrelevant to growth, and deliberately not used (open query space §4.2): `security_barrier` blocks predicate pushdown, which would make every query slower. |
| Drop the views and let callers read tables | Loses the compiled D41/D48/D54 rules and the public contract. Callers would re-derive visibility and get it wrong. |
| **Store, at write time, every value that reads filter, sort or join on; keep the views and make them read the stored values** | **Chosen.** Most writes are asynchronous pipeline work with no interactive deadline (archive and the first forget hide run in the request and pay the maintenance cost there, bounded by one document); reads are interactive under a 5-second deadline shared by people and agents. Moving the work to the write side puts it where time is cheap, and an index on the stored value makes the read proportional to the page. |

### 5.1 What "store at write time" must guarantee

A stored value is only acceptable if it can never show something the view
definition would hide. Three guarantees make that true:

1. **Same transaction.** The value is updated in the same database
   transaction as the change that affects it: a write, a version
   supersession, an archive, a forget hide, a merge or an unmerge, a review
   queue change. A reader therefore sees either the old state with the old
   value or the new state with the new value, never a mix. This is what keeps
   D48 immediate: the transaction that hides a forgotten document also
   corrects every count it contributed to. Writes become more expensive, but
   the extra cost is bounded by what the change touches (one document's
   mentions, one merge cluster), and it is mostly paid in the background
   (archive and the first forget hide pay it in the request).
2. **Parity tests.** The read-time definition the view uses today is kept as
   a test oracle. Tests apply every kind of write to fixtures, including the
   D48 deletion matrix, and assert that the stored value equals what the
   oracle computes.
3. **Scheduled reconciliation.** A periodic job recomputes stored values from
   the base tables, repairs any difference and reports it as a defect (an
   ERROR with a stable code, D158). Drift should never happen; if it does,
   it is a bug in a write path, and the job makes it visible.

### 5.2 How this fits D89 and the single authority

D89 says "application code may not reconstruct evidence counts or review
state from base tables". The intent was to prevent a second, drifting copy
of D54's rule in `QueryEngine`: two pieces of code that each decide what a
count means. A value maintained by the engine's own write paths, in the
same transaction, proven equal to the view's definition and reconciled on a
schedule, is not a second authority. It is the same authority, computed at a
different time. `memory_v1` stays the public and semantic authority; the
engine's retrieval keeps consuming it, alongside the bounded internal
lookups it already makes (for example the archive annotation in
`surfaces/query_engine.py`), and application code still does not reconstruct
counts or review state on its own. D180 clarifies D89 that way; it does not
drop D89's intent.

The same reasoning applies to the open query space's statements that counts
are "never from cached claim counts" and that "a stored support-state column
that can drift from that queue is forbidden" (§3.3). The forbidden thing is
a value that **can drift**. The three guarantees above are what make a stored
value unable to drift unnoticed.

The base tables already carry D54's cached `evidence_count` and
`contradict_count` columns on `relations` and `observations`. They are
recounted when a fact decision is applied (`spine/apply_fact_decision.py`
`_recount_fact`) and when lifecycle reconciliation removes or archives
content (`workers/reconcile.py`, `spine/lifecycle.py`). But they count
distinct documents with current testimony straight from base tables. The
public counts come from `v_memory_fact_claim_live`, which reads claims
through `claims_live` (the D48 live-lineage filter) and adds carried
periodised claims, so the two can differ, and nothing proves they are
equal. D180's contract,
parity with the view definition and reconciliation against it, is what such
a column needs before a view may read it.

## 6. Which reads are "supported"

A growth guarantee needs a definite list of reads. Customers may send any
read-only SQL; no engine can make every possible query fast. The list is:

1. the remember.dev console's statements (UMC
   `web/src/lib/memory/memoryQueries.ts` and `memoryChoices.ts`), as the
   design §7.1 defines them: each list with no filter or one filter, with
   every order, on the first and next page, and every detail and choice
   statement. UMC's
   suite A registry samples them with representative parameters today and
   grows to this coverage. Statements combining several filters are best
   effort: one list's builder can emit thousands of them, and only an index
   per combination could serve every rare intersection;
2. the four assured operations (`resolve_entity`, `claims_and_sources_context`,
   `facts_context`, `combined_context`) with representative arguments;
3. the documented examples: the shipped `examples.*` saved queries and every
   runnable read the docs site shows (SQL statements and HTTP read
   operations such as `search_documents`), except examples written to show a
   rejection or a wrong answer.

Customer SQL outside this list stays best effort under the query space's
existing limits (§4.3: statement timeout, memory, temp and row caps).

Putting console SQL in the public engine repository reveals nothing new: the
console sends it from the browser, where anyone using it can read it.

### 6.1 Keeping the console list in sync

The console's SQL lives in the private UMC repository; the catalog lives in
the public engine repository. Options considered:

| Option | Verdict |
|---|---|
| The engine fetches UMC's statements | Rejected: the engine's pull-request CI also runs fork pull requests, which must work without private UMC credentials, and the engine would depend on UMC to test itself. |
| A UMC check requires exact equality with the engine catalog | Breaks UMC `main` whenever the engine catalog changes first, which is the normal order (the engine must accept a pattern before the console ships it). |
| **UMC exports its supported statements; the engine keeps a copy; a UMC check requires that every entry of that export appears, with matching content, in the engine catalog** | **Chosen.** The export holds the supported shapes of design §7.1, not the best-effort filter combinations. Subset by content: the UMC change fails until the engine catalog contains the new or changed statement and that engine change has passed the growth gate. Extra entries in the engine catalog (a statement UMC no longer sends) produce a warning and are removed in a later engine change. |

The export calls each case builder with placeholder IDs and replaces them
with named roles (`heaviest_document`, `hub_entity`, …). The engine's
synthetic dataset supplies the real ID for each role, so the same statement
runs at every scale.

## 7. How to test growth

### 7.1 Measure work, not milliseconds

Time on shared CI runners is noisy. The number of 8 KiB database pages a
query touches is far less so: for given plans and data, PostgreSQL reports
nearly the same `shared hit + shared read` count on every run, whether the
pages were cached or not (planning is counted, and a cached plan can make a
later execution's count differ slightly). That is the number `EXPLAIN (ANALYZE, BUFFERS)` prints, and
`pg_stat_statements` records the same counters per statement.

The gate compares this work at two sizes of the same synthetic deployment, 10
times apart. If a pattern does work proportional to the page, the work at the
larger size is about the same: B-tree lookups get one level deeper, which
adds a page per lookup at most. If it does work proportional to the
deployment, the work grows about tenfold. A threshold of 2× separates the
two cleanly and still allows logarithmic growth.

`pg_stat_statements` is preferred over explaining one statement because a
read can span several statements and connections: the query sandbox resolves
ranked-search bridge bindings with separate nomination statements before the
outer statement (`surfaces/query_sandbox/executor.py`), the P1 adapter reads
through a cursor with `FETCH` (`adapters/p1_ranked.py`), and the assured
operations run several reads. With `track = top`, `track_utility = on` and
`track_planning = on`, the server-wide statistics count every top-level
statement, the cursor work inside each `FETCH`, any nested function work
inside the statement that called it, and planning, in the same
`shared_blks_*` counters (`contrib/pg_stat_statements/pg_stat_statements.c`,
PostgreSQL 18). Resetting them before a run on a server that runs nothing
else makes their sum the read's total work. Plans for diagnosis come from
`auto_explain` during the work run, because the executor's public explain
path substitutes placeholder rows for the bridge. The work run raises the
statement timeout so slow patterns can be counted; the latency run keeps the
production per-read limits, and only its principal is exempt from the rate
quota, which limits how often a principal reads, not how long one read
takes.

Time is still checked, as a secondary and generous gate: interactive
patterns at the reference size must have p95 ≤ 1,000 ms, 20% of the
5-second deadline, leaving room for network, concurrency, slower hardware and
customers larger than the reference.

### 7.2 Sizes and fan-out

The owner and the lead chose a **reference scale of 100,000 documents**,
compared with **10,000**. The other tables are scaled per document using the
Brain's ratios (aggregate counts read on 2026-12-11, §2.2):

| Per live document | Brain (40 documents) | Ratio | At 10,000 | At 100,000 |
|---|---:|---:|---:|---:|
| Visible versions | 41 | 1.03 | 10,250 | 102,500 |
| Sections | 353 | 8.8 | 88,000 | 880,000 |
| Current chunks | 470 | 11.75 | 117,500 | 1,175,000 |
| Current claims | 2,602 | 65 | 650,000 | 6,500,000 |
| Mentions (all resolved) | 5,967 | 149 | 1,490,000 | 14,900,000 |
| Resolution decisions | 5,967 | 149 | 1,490,000 | 14,900,000 |
| Survivor entities | 1,681 | 42 | 420,000 | 4,200,000 |
| Current aliases | 4,109 | 103 | 1,030,000 | 10,300,000 |
| Entity × document rows | 1,954 | 49 | 490,000 | 4,900,000 |
| Merge events | 300 | 7.5 | 75,000 | 750,000 |
| Observations | 3,055 | 76 | 760,000 | 7,600,000 |
| Relations | 532 | 13.3 | 133,000 | 1,330,000 |
| Evidence links per fact | sample of 200 facts | 1.0 | 893,000 | 8,930,000 |
| Tag assignments (7 tags) | 80 | 2.0 | 20,000 | 200,000 |

Skew, also from the Brain: the largest document has 336 claims, against a
mean of 65; the most-mentioned entity has 110 mentions across 10 documents
(25% of documents); a subject entity carries up to 83 facts; 100 distinct
predicates. The synthetic dataset reproduces these shapes: a fixed-size
heaviest document at both scales, a hub entity mentioned in a fixed share of
documents (so its mentions grow with the deployment, as real hubs do), and a
fixed predicate vocabulary.

Entities grow linearly with documents here. Real corpora usually reuse
entities, so entity counts grow more slowly; the linear choice is the
heavier one and is deliberate.

The Brain has no archived, forgotten or multi-version documents worth
mentioning, so those shares are synthetic choices: enough deleted, archived
and superseded rows that every D48 filter has something to exclude.

### 7.3 Vectors

Embeddings are 1,536-dimensional (`vector(1536)`, 6 KiB each). At 100,000
documents every claim, chunk, fact and entity would need one: about 20
million vectors, roughly 120 GB before HNSW indexes, and many hours to build
the indexes. A standard GitHub-hosted runner cannot hold that; a paid larger
runner could, at a cost the growth test does not need (below).

The growth gate does not need the full set. The relational work around
nomination, the D142 confirmation and eligibility joins, is what this policy
is about, and it runs against the full relational data. The ANN index's own
work is a separate question: D142 notes that its candidate bound does not
bound HNSW graph visits, and its scaling stays under D142's recall and
latency qualification. So the dataset gives embeddings to a **fixed number
of rows per target, the same at both sizes of a pair** (10,000, or every row
of the target in the pair's small dataset if it has fewer), which holds the
ANN index size constant between the sizes, spreads them uniformly, and keeps every other
row at full scale. The gate then measures the confirmation and hydration
work against the full relational data. The ANN index's own scaling stays
under D142's recall and latency qualification (`benchmarks/p1_ranked/`).

### 7.4 Runner capacity

`writeitai/remember-stack` is public. The writeitai self-hosted runner pool
refuses public repositories (Autoboard `infra/prod.yaml`
`ci.runner_pool.runner_group.access`). GitHub documents that standard
GitHub-hosted runners are "free and unlimited on public repositories", with
4 CPUs, 16 GB RAM and 14 GB of SSD for `ubuntu-latest`
([runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners),
retrieved 2026-12-11), and that "each job in a workflow can run for up to 6
hours" ([limits](https://docs.github.com/en/actions/reference/limits),
retrieved 2026-12-11).

Estimated footprint of the 100,000-document dataset from the table above:
roughly 80 million rows across the base tables. At an assumed 150–300 bytes
per row including indexes, that is about 15–25 GB, plus the bounded vector
subset and the BM25 indexes. That exceeds the documented 14 GB guarantee;
many GitHub-hosted Linux VMs also have a large temporary disk at `/mnt`,
but not all do, so the job must measure the space it actually gets. Generation is SQL-side (`INSERT … SELECT` over `generate_series`
with deterministic hashing), so its time is dominated by index maintenance;
an estimate of 30–90 minutes on 4 CPUs is plausible but unmeasured.

These are estimates. The implementation measures the real footprint and
times before the reference job becomes required, and records them in the
design. If the reference pair does not fit a GitHub-hosted runner, the
options are a paid larger runner or a UMC-side job on the private pool that
checks out this repository; both need an owner decision. The scale is not
reduced to make it fit.

### 7.5 Pull requests need a cheaper check

The PR fast gate targets under ten minutes of required checks
(`design/operations/pr-ci-fast-gate.md`). A 10k/100k run does not fit that.
Options:

| Option | Verdict |
|---|---|
| Run the reference pair on every relevant PR | One to three hours per PR; too slow for the change rate (two or three releases a day). |
| A "plan shape" check (forbid certain plan nodes) | Needs a rule for which nodes are bad. A sequential scan over a small table is fine; an index scan feeding a sort over every row is not. The rule would be a second, weaker definition of growth. |
| **The same harness on a smaller pair 10 times apart** | **Chosen.** The same growth gate (2×) on the same patterns, at sizes that generate and measure within the PR gate's ten minutes (1,000 and 10,000 documents to start; both shrink together if measurement shows they do not fit). A linear pattern still grows tenfold. What it can miss is a plan that only changes at large sizes; the nightly reference run catches that within a day, and the release gate before customers see it. |

## 8. Production backstop

Synthetic data cannot anticipate every shape a customer's data takes. Rule 6
adds a production signal: each catalog pattern has an ID, and the engine
already measures `elapsed_ms` for every query (`QueryResult/v1` and the audit
event in `surfaces/query_sandbox/audit.py`). The audit trail is not drained
by any sink today, and the hosted runtime sends only coded error reports
(UMC D107). The simplest backstop that fits both is engine-side: the engine
recognises a catalog pattern by the statement hash its executor already computes
(no SQL text is kept or sent), keeps two hourly counters per deployment and
pattern group in each process's memory (reads, and reads over 2,500 ms; p95 exceeds
2,500 ms exactly when more than 5% of reads do), and logs one coded ERROR
(D158) for an over-budget hour. What production can tell apart is coarser
than the catalog: entries that bind the same statement to different terms
share a statement hash, and an HTTP read such as an assured operation is
known only by its route, so these form groups. Self-hosters receive the whole record through whatever
error handler they attach. remember.dev's metadata-detail error reports carry
the stable code but no record fields and never the deployment ID (D107);
forwarding the group name, a fixed catalog identifier, is a UMC change made
with the delivery. UMC's Brain checks stay the post-release smoke test on
real data.

Rejected: a client-sent pattern label on `/query/sql`. It changes the public
API, and a label the engine cannot verify is a free-form string in
telemetry.

## 9. Superseded and amended decisions: audit

Both repositories were searched for decisions and designs that this policy
changes.

**remember-stack, marked in this change:**

| Where | What changes | What stays |
|---|---|---|
| D44 | Resolving endpoints by a recursive walk of the merge redirects on each read is historical execution; a stored survivor mapping supplies the survivor. | Deployment-keyed, cycle-safe survivor resolution and endpoint retention. |
| D89 | "Application code may not reconstruct evidence counts or review state" is clarified: engine-maintained stored values under D180's contract are part of the single authority. | Retained operations read `memory_v1`; no second authority in application code. |
| D149 | Read-time demand pruning is no longer the scaling strategy for values that reads sort, filter or join on; those are stored. Its forward and reverse redirect walks are marked as the execution of the time; a growing merge expansion must still do work proportional to the page. | Pruning unrequested statistics stays a valid optimization; request embedding reuse is unchanged. |
| Effective time and section references design (D140 historical belief check, filter-only document walk) | Where a fact's surviving evidence lineages grow with the deployment, how the check executes falls under D180; the capped filter-only walk is shipped execution, and a supported filter reaches rare matches through a direct access path. | Its eligibility and clock semantics; the pinned belief instant, the immutable candidate order and the cursor. |
| Open query space design (bound two-layer examples) | The RIGHT query, predicate discovery, divergence and full audit trail are known growth defects until bounded forms replace them. | The four lessons the examples teach. |
| Archive and forget design §3.5 (forget list) | `GET /forgets` gains a page. | The forget record and its statuses. |
| D153 | The rejection of persisted activity flags and visibility projections and demand-prunable read-time counts no longer bind where a supported read's work would grow; stored values are allowed and expected under D180's contract. | Shared eligibility, provenance order, the endpoint rule, the accepted partition-probe overhead (it grows with a deployment's age, not its size), the ban on guessed time bounds and all correctness boundaries. |
| D159 | Forget's hiding transaction also updates, with the row locks that takes, the stored values that depend on the document; the "no lock beyond the lineage row lock" clause is amended. | Immediate hiding, the forget record, the re-ingest guard and the sweep. |
| D163 | The per-row recursive survivor walk for each stored endpoint is replaced by a stored survivor mapping under D180's contract. | Evidence-first eligibility, endpoint semantics, deployment-keyed lookups. |
| Open query space design §3.3 and §9 gate 4 | The "Counts" row and the stored support-state rule now permit stored values under D180's contract, maintained with every queue change and every archive or unarchive (D159); a value that can drift stays forbidden. | D41/D48/D54/D159 semantics, the view surface and manifest rules. |
| P1 search design §8.2, §8.6 and §8.7 | "No counts are cached", the absorbed-member and redirect walks, the HNSW exhaustion count over every searchable row and the persisted-activity-flag exclusion now state what was built and what D180 requires. | Ranking, nomination, confirmation and exhaustion semantics; partition fanout. |
| Shared retrieval eligibility design (banner, §3, §4.1, §4.3, §8) | Each clause that forbids a persistent projection, prescribes read-time counts or prescribes the per-endpoint recursive walk now distinguishes the shipped execution from D180's contract. | Eligibility, provenance order, endpoint semantics, partition-probe overhead, no guessed time bounds. |
| P2 graph design (private entity node view, one-hop guard) and registries design (redirect invariant) | Computing the survivor closure and survivor provenance over the whole deployment on each read, and expanding a growing merge cluster in the guard, are growth defects; a stored survivor mapping and candidate-bounded provenance are the remedy. | A merge is a redirect, never a rewrite; stored IDs still resolve; un-merge stays reversible; D48 membership; the guard's truncation. |
| Document inventory design §4 | Filtering by status walks the order index until a page fills; that was accepted as inherent. Under D180 it is a growth defect whose remedy is a stored, indexed filter value (not a sort key, so §3's objection to moving order keys does not apply; D154 already accepts rows entering or leaving a filtered listing). | The immutable `first_seen_at` order. |

**Checked and not affected:**

- D54's counting rule and its cached base-table counts: D180 adds the
  contract under which a view may read such counts; the meaning of a count is
  unchanged.
- D83's "retained operations consume `memory_v1`": unchanged.
- D142's ranked-search budgets and its "ungated until measured" larger sizes:
  D142 governs ranking completeness and latency of the ANN and BM25 indexes;
  its patterns also become catalog patterns and pass D180's gates.
- D154's pagination contract: it already requires keyset pagination for
  browse lists, which is D180 rule 1.
- D23's D153 amendment and the PostgreSQL schema design's partition-pruning
  contract (linear monthly-partition probes for UUID lookups): that overhead
  grows with how many months a deployment retains, not with how much it
  holds, so D180 leaves it under D153's own measurement.
- The open query space's §10 recorded deferrals: none is triggered by an
  observed read-performance miss. The pgvectorscale entry concerns the ANN
  index implementation, whose own work stays under D142's qualification.
- PR #820's original recommendation to keep the recursive survivor lookup
  until a measured miss is superseded by D180 rule 0; a per-row recursive
  walk is a growth defect, and a stored survivor mapping is the default
  remedy. #820 merged as D181, which stores the survivors at write time.

**ultimate-memory-cloud, marked in a separate pull request after this one
merges:** the Memory search design (`design/designs/fe/memory-search.md`),
which binds "entity browse calculates exact mention and document counts …
before applying the page limit"; the Brain production checks design, which
gains a pointer to the pre-release gate; and the working agreement's review
rule.
