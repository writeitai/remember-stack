# Is indexed current entity membership worth maintaining?

> **Outcome (2026-12-11).** Yes. [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment)
> made a read that grows with the deployment by construction a defect without
> waiting for a measured miss (rule 0), and
> [D181](../../decisions.md#d181-entity-survivors-are-stored-at-write-time)
> adopted the stored survivor mapping. The binding contract is the
> [stored entity survivors design](../designs/entity_survivor_mapping_design.md).
> This analysis first asked whether a measured miss justified the mapping;
> that framing and its qualification gate are superseded. The evidence,
> alternatives and cost reasoning below remain the record behind the design.

The live lookup bug is fixed. The question was whether replacing a read-time
walk of merge redirects with a stored answer improves real fact reads enough
to justify keeping that answer correct through every identity mutation.

## What users would gain

A fact keeps the entity ID it was originally written against. If A merges
into B, and B later merges into C, a lookup for C needs the facts attached to
A, B and C. D21 records the immediate redirects so an operator can undo one
specific merge. The same chain supplies both directions of the retrieval
lookup:

| Operation | Baseline in #813 and current main |
| --- | --- |
| Browse observations or relations by one endpoint | Walk backwards from the requested terminal ID to enumerate original IDs. Use those IDs to probe the appropriate fact index, globally order the candidate rows, then test evidence until the page is full. |
| Browse relations by both endpoints | Drive off the subject's members. Resolve each candidate's stored object by key and check it independently against the requested object. |
| Ranked observations | Use membership in the raw-scope budget probes and in nomination, which requests one extra candidate to disclose the result cap. Confirm nominated facts by fact ID and resolve their stored subject before accepting them. |
| Other consumers | D163 resolves stored endpoints by key and checks each distinct endpoint through `memory_v1.entities_current`. Its presence check walks the group's members to find a live document binding or mention. Claim, graph, recognition, and profile callers have their own constraints. |

With 26 members, PostgreSQL can run the index scan on the fact table 26 times
inside one SQL statement. The loop count is server-side work. Neither
alternative adds 26 application round trips. An indexed membership projection
could replace the reverse redirect walk with an index range over the member
IDs and replace forward walks with keyed reads. If browse still drives off
those same member IDs it can still make 26 fact index probes, then sort
candidates and qualify their evidence. A plan with a single scan node can also
make many internal index searches. Attribute the work from the executed plan
and buffers, alongside the request count and elapsed time.

When both relation endpoints are specified, the second endpoint's forward
walk can run per candidate before sorting and limiting. P1 can repeat the
reverse walk in the scope budget statements and in nomination. Repeated
endpoint checks and visibility work are separate from the initial member
enumeration. Similar loop counts across those nodes cannot establish their
relative cost because cache locality, row width, evidence fanout, and query
planning differ.

A current survivor is distinct from a time-valid fact. Browse pins the
belief/ingest instant and uses a keyset cursor. Identity membership is resolved
from the current database snapshot for that operation. A merge between pages
can change membership. This design must preserve that behavior, browse's evidence gate, ranked endpoint
visibility, and the fact IDs and ordering that callers see.

Sources: [#813 implementation and qualification](https://github.com/writeitai/remember-stack/pull/813),
[SQL query shapes](../../src/rememberstack/surfaces/query_engine.py),
[shared reverse walk and D163 endpoint lookups](../../src/rememberstack/spine/retrieval_eligibility.py),
[D154 cursor contract](../../decisions.md#d154-one-pagination-contract-browse-lists-page-ranked-results-disclose-sql-caps-refuse-silence),
[PostgreSQL 18 multicolumn indexes](https://www.postgresql.org/docs/18/indexes-multicolumn.html)
and [EXPLAIN](https://www.postgresql.org/docs/18/using-explain.html), consulted 2026-12-10.

## Evidence available today

- **WriteIt Brain on v0.22.28.** The same survivor returned 47 distinct
  observations over three pages, up from three, and one previously missing
  incoming relation. Ranked lookup returned ten facts with zero hydration
  drops. This is a functional check. Request duration also includes network
  and, for ranked lookup, query embedding. It does not isolate database work.
  [Rollout readback](https://github.com/writeitai/ultimate-memory-cloud/pull/1623)
- **The actual #813 SQL on local PostgreSQL 18.6.** Unmerged, 26-member, and
  1,025-member groups used indexed fact reads after adding 100,000 unrelated
  rows to each fact table. A warm synthetic 1,025-member case had about
  21 ms generic-plan and 150 ms custom-plan browse p95. This compared plans
  of the shipped path. It did not time a stored mapping against it.
  [PR qualification](https://github.com/writeitai/remember-stack/pull/813)
- **Reduced SQL on local PostgreSQL 17.** A synthetic store with 250,000
  entities and one million relations produced about 68 ms for the initial
  relation scan, 2.9 ms for the scoped walk with 26 index probes, and
  0.06 ms for the stored mapping with those probes. With 8,193 members an
  unfenced mapping could still choose a scan. The fixture omitted production
  evidence checks and used a different server major. It supports exploring
  the mapping. It cannot establish the gain on the supported engine.
- **Other fact read costs.** D163 found a large evidence qualification
  multiplier. #816 fixes a different broad scan by binding the claim evidence
  rows before checking each fact's visibility. A plan dominated by eligibility,
  sorts, or provider time needs that cost addressed where it occurs.
  [D163 evidence](evidence_driven_fact_eligibility_20261127.md) ·
  [#816 claim evidence change](https://github.com/writeitai/remember-stack/pull/816)

The evidence establishes correctness and some scale headroom. It leaves the
distribution of group sizes, cost attributable to redirects inside each real
read shape, and added merge and undo cost unmeasured.

## Alternatives

| Choice | Read work | Write and operations cost | When it wins |
| --- | --- | --- | --- |
| Keep #813 | Scoped reverse walk, keyed forward walks, indexed fact reads. | No added persisted state. | Current evidence favors this. Keep it if merge traversal is a small fraction of actual work or existing budgets hold across the relevant distribution. |
| Sparse survivor table | Fetch the terminal ID and its merged members via keys. A verified terminal contributes itself. Point lookup uses the entity key plus the sparse mapping when merged. | Two narrow indexes over merged members, same-transaction maintenance and a validated backfill. Merge moves one row per absorbed member, including insertion of the absorbed root. Undo rewrites the detached subtree and deletes its root's mapping. | First stored candidate if baseline profiling warrants one. It avoids locking and rewriting descendant entity rows during a forget. |
| Column on `entities` | One entity-row lookup for a stored root. One index range for browse. A nullable column with self implicit can keep the index sparse too. | Fewer tables and joins. Updating indexed values on member rows requires entity tuple versions and index work. Every entity write and schema rollout must preserve the invariant. | Use if the simpler SQL yields a meaningful advantage and measured write cost on real entity rows is acceptable. |
| Canonical endpoint indexes on facts or a separate ordered fact projection | One ordered range per requested group could avoid member-by-member fact probes. Evidence qualification still applies. | Every moved endpoint can reindex all affected facts, including relations with two endpoints. Historical rows and future inserts need the same rules. | Consider only if selective fact probes and sorting still dominate after testing membership. Separately justify cost on large merges, unmerge, and forget. |

Two changes can reduce the measured bottleneck using the existing identity
record. If the second-endpoint walk repeats, measure a statement that checks
the distinct candidate endpoints once, or materializes the opposite
membership set once when it is small. If the browse sort dominates, measure
ordinary endpoint indexes that also carry the browse sort key. A per-member
prefix of already eligible rows can supply a global top page. Applying a cap
to raw rows before eligibility could drop valid answers and is excluded.
These candidates have different costs for large groups and mostly
ineligible rows. Compare them on the same fixtures.

A column update that changes an indexed survivor value also rules out
PostgreSQL's heap-only tuple optimization for that update. Ordered
fact endpoint designs must preserve fact timestamps, labels and reuse keys.
For example, touching `updated_at` can reorder profile salience and trigger
paid re-embedding for an otherwise unchanged input. Measure write cost
without changing those semantics.

[PostgreSQL 18 index ordering](https://www.postgresql.org/docs/18/indexes-ordering.html) ·
[Heap-only tuples](https://www.postgresql.org/docs/18/storage-hot.html),
consulted 2026-12-10.

For a merge of a group with `m` original IDs and `f` associated fact endpoints,
a flat entity projection moves up to `m` associations. An ordered fact
projection moves up to `f` index entries. Both can be large. A succession of
merges can move the same association multiple times. Record affected sizes,
WAL, buffers, row lock duration and identity epoch hold time rather than
assuming merges are cheap or rare.

## Why rule 0 decides it

The evidence above measured cost on today's data. D180 asks a different
question: does the read, by construction, do work that grows with the
deployment? For the survivor walk it does, in two ways the evidence could
not show at 40 documents:

- **A filter on a survivor column has no index.** `memory_v1` exposes a
  fact's subject and endpoints as survivors. "Observations whose subject is
  C" must compute the survivor of every observation's stored subject before
  it can compare it with C, because no index holds the result of a recursive
  walk. That work grows with the number of observations, not with the page.
- **Every row on a page pays a walk.** Even when a page is selected by
  another index, each returned row walks its chain, and chains on hub
  entities lengthen as merges accumulate.

Neither depends on the measured p95 of today's workload, so the measurement
gate of the earlier recommendation no longer decides anything. Measurement
still confirms the prediction before and after the change (D180 §3).

## Simpler query fixes considered

Two cheaper changes were evaluated against the defect:

- **Check the opposite relation endpoint once per distinct candidate**, or
  materialize the opposite membership set once when it is small. This removes
  repeated forward walks inside a two-endpoint browse statement.
- **Ordinary endpoint indexes that also carry the browse sort key**, so a
  per-member prefix of eligible rows can supply a global top page.

Both reduce constant factors in particular statements. Neither makes a
filter, join or sort on a survivor column index-served, so neither removes
the rule 0 defect, and the stored mapping makes the first one unnecessary
(the opposite endpoint becomes a key lookup). The second remains a possible
refinement of per-member fact probes and is not part of D181.

## Recommendation

Build the stored survivor mapping described in the
[binding design](../designs/entity_survivor_mapping_design.md): one row per
entity naming its terminal (a terminal names itself), maintained by database
triggers in the redirecting transaction (so previous-release writers
maintain it too), read through `v_memory_entity_survivor` as a plain read of
the table that is index-served in both directions and from joins,
backfilled by the migration in short batches under the identity epoch, and
reconciled daily from the redirects. The sparse variant in the table above
stores only members, but its view must add the terminals from `entities`
through a `UNION ALL` with a `WHERE` branch, which PostgreSQL cannot probe
from a join; measured on the synthetic dataset, a page of one fact then read
every terminal of the deployment
([design §13](../designs/entity_survivor_mapping_design.md#13-alternatives)).
Compared with the proposal this analysis first accompanied, the design drops
the readiness record and the reader fallback: the migration switches the
view only after the backfill has completed, and the mapping commits with
every redirect change, so no reader can observe a partial mapping.

The mapping removes the walks and makes a read filtered by survivor
proportional to the group instead of the deployment. It does not bound a page
over one large group, which still probes every member's facts and orders the
whole group's candidates before the limit, nor a mention read filtered by
survivor; both remain D180 violations
([design §7.3](../designs/entity_survivor_mapping_design.md#73-what-this-bounds-and-what-remains)).
