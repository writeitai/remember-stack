# Read performance — binding design

*Accepted 2026-12-11 with
[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment).
Authority: owner approval of the policy on 2026-12-11. Rationale and evidence:
[read performance analysis](../analysis/read_performance_growth_policy.md).
Delivery order: [plan](../plans/read_performance.md). This design does not
claim that any part of it ships; the plan and the code say what does.*

## 1. Purpose

A supported read must cost about the same on a deployment with 40 documents
as on one with millions. This design makes that a rule, says how the engine
meets it, and says how it is tested before release and watched in
production.

Why it matters: the `memory_v1` views are not only what the remember.dev
console reads. They are the public query surface that customers' own agents
query (open query space design §1, principle 1). A view whose cost grows with the
deployment is slow for every customer, so the fix belongs in the engine.

## 2. Terms

- **Deployment size** — the number of live documents in one deployment and
  everything derived from them: versions, sections, chunks, claims, mentions,
  entities, facts and evidence. A deployment is one PostgreSQL database (D68, D182).
- **Page** — what one read returns: the rows of one list page (at most the
  requested limit, D154), or one item with its bounded linked lists, or the
  bounded result of an assured operation.
- **Work** — the number of 8 KiB database pages a read touches: PostgreSQL's
  shared buffers hit plus read, the counters `EXPLAIN (ANALYZE, BUFFERS)`
  prints. For fixed plans and fixed data it is far less sensitive to cache
  residency and machine load than wall time (planning is included, and a
  cached plan can make a later execution's count differ slightly), which
  makes it a stable measure on noisy machines.
- **Supported read pattern** — one entry of the workload catalog (§7): a
  console statement, an assured operation call or a documented example, with
  representative parameters.
- **Hub** — a row whose related set grows with the deployment: an entity
  mentioned in a fixed share of all documents, a predicate used across the
  whole deployment, an observation restated in many documents.
- **Stored value** — a column or row in the engine's private schema whose
  content is fully determined by other stored data, kept so that reads need
  not compute it. Examples: an entity's live mention count, a fact's evidence
  lineage counts, whether a document lineage is live, the surviving entity of
  a merged entity, a lineage's current version.
- **Authority** — the base data a stored value is computed from, and the
  read-time definition the view uses today. The authority decides what is
  true; a stored value is a copy of its result.

## 3. Rule 0 — growth reasoning is enough to act

If a supported read pattern, by construction, does work proportional to the
deployment's size, it is a defect now, whatever current timings say. Fix it
without waiting for a production miss.

Typical signs, each readable from the SQL and the schema without data:

| Sign | Example |
|---|---|
| A per-row aggregate over an unbounded set feeds a sort or filter | entities ordered by mention count; observations ordered by evidence count |
| A per-row recursive walk | resolving every fact's subject through the merge chain at read time |
| A join or filter with no usable index | `ILIKE '%term%'` over every name; a rare status filter walking the order index |
| Offset pagination | `OFFSET 5000` reads and discards 5,000 rows |

Scale is a requirement of this system (`CLAUDE.md` Rule 2: it targets
millions of documents). Heavy deployments are therefore a known requirement,
and fixing growth defects is consistent with YAGNI.

Measurement on synthetic data (§8) confirms the prediction before and after a
fix and guards against regressions. It is not a gate that must pass before
anyone may act. PostgreSQL's planner can surprise in either direction, which
is why the prediction is confirmed, not why action waits.

## 4. Rule 1 — work proportional to the page, not to the deployment

Every supported read pattern satisfies all of these:

1. **Index access.** Every table access is an index lookup or an index range
   scan. Rows examined per row returned stay bounded as the deployment grows.
   A scan is acceptable only over a table whose size does not grow with the
   deployment (for example the tag registry).
2. **Bounded pages with keyset pagination.** Lists whose size can grow with
   the deployment return a bounded page and continue from the last row's
   sort key and ID (D154). No offsets. An independently capped collection,
   such as D156's tag registry (`GET /tags`), may be returned whole.
3. **Bounded per-row work.** The work spent on each examined row must not
   grow with the deployment. A lookup by key costs a logarithmic number of
   pages and is fine. An aggregate or recursive walk over a set that can grow
   with the deployment is not, even when it is computed for one row: a hub
   entity's mention count grows with the deployment, so computing it at read
   time on the hub's detail page violates this rule.
4. **Indexable filters and orders.** A value a read sorts, filters or joins on
   is a stored, indexed value before the read starts, or a comparison of one
   with the statement's evaluation instant (D41). Ranked search is the other
   case: a score that depends on the request's own query (a BM25 score, a
   vector distance) cannot be stored, so D142 computes it over indexed
   inputs and sorts a bounded candidate set by it. A filter whose matching rows are
   rare must be served by an index that finds them directly, not by walking
   another order until a page fills.

Allowed and not allowed, by example:

| Read | Verdict |
|---|---|
| 50 documents by `first_seen_at` with keyset continuation | allowed: one index range scan |
| A document page listing up to 200 of its own claims | allowed: bounded by the document, not the deployment |
| A document row showing the count of that document's claims | allowed: display-only, bounded by one document (§5.4) |
| 50 entities by most mentions, counting mentions at read time | defect: sorts on an aggregate over every entity |
| The hub entity's detail page computing its mention count | defect: per-row aggregate over a set that grows with the deployment |
| A fact page resolving its subject through a recursive merge walk | defect: per-row recursion; store the survivor (§5) |
| A name search with no match scanning every entity | defect: the filter has no usable index |

## 5. Rule 2 — store at write time what reads filter, sort or join on

### 5.1 What is stored

Counts, liveness or visibility, survivor IDs and current-version pointers,
and any other derived value a supported read filters, sorts or joins on, or
shows on a row when computing it would violate rule 1. Each stored value is
indexed for the reads that use it.

A stored value never depends on the instant a read evaluates. A fact or
version can become current when its validity interval starts, with no write.
Such currency stays a read-time comparison of stored, indexed temporal inputs
(validity and transaction-time endpoints, effective periods) with the
statement's one evaluation instant (D41); what is stored is everything that
changes only when something is written.

Prefer stored values whose maintenance touches a bounded number of rows per
change. For example, a mapping from each merged entity to its survivor
changes only the members of a merge; copying the survivor onto every mention
and fact would rewrite every row that mentions a hub.

### 5.2 The maintenance contract

A stored value may be read by a view only when all three hold:

1. **Same transaction.** It is updated in the same database transaction as
   every change that affects it: an ingest write, a version supersession or
   currency transition, an archive or unarchive, a forget hide, a merge or
   unmerge, a review-queue change. Every reader therefore sees either the old
   state with the old value or the new state with the new value. This keeps
   D48 fail-closed deletion immediate: the transaction that hides a forgotten
   document (D159) also corrects every stored value that document
   contributed to. The update may be made by the write path's own statements
   or by a database trigger; the tests below are the same either way.
2. **Parity tests.** The read-time definition the view uses before the value
   is stored is kept, in tests, as an oracle. Tests apply every change listed
   in 1 to fixtures, including the D48 deletion matrix
   (`src/rememberstack/spine/query_space/d48_deletion_matrix.json`) and merge
   chains, and assert that the stored value equals the oracle after each one.
   A migration that introduces a stored value also proves, on the synthetic
   datasets of §8.2, that every affected view returns the same rows before and
   after.
3. **Scheduled reconciliation.** An engine maintenance task recomputes each
   stored value from its authority in bounded keyset batches, repairs any
   difference in a transaction that re-checks the authority, and logs one
   ERROR with the stable code `stored_value_drift` (D158) naming the value and
   the number of keys repaired, never content. Drift is a bug in a write path:
   the repair keeps readers correct and the error makes the bug visible. The
   starting cadence is daily; a migration that introduces a stored value also
   backfills it.

**Upgrades (D160).** The previous release keeps writing while a release's
migrations run, so a view may read a stored value only once every writer
that can run against the database maintains it and the backfill is complete.
Maintenance by a database trigger covers the previous release's writes too,
so the migration can create the trigger, backfill and switch the view
together. Maintenance in application code takes two releases: the first
maintains and backfills the value while the view still computes it. The
second runs once the first is the oldest release still writing: its
migration reruns the backfill as a catch-up, which repairs anything the
release before the first wrote after the first backfill, and then switches
the view. Readers matter too: a reader whose repeatable-read snapshot
predates the completed backfill would read the new view definition over
rows whose stored values it cannot see. The cutover accounts for every such
snapshot (for example by switching the view only after they have ended);
the exact sequencing belongs to each migration's design.

### 5.3 Why write time, and why not materialized views

Writes are mostly asynchronous pipeline work with no interactive deadline;
the synchronous ones, an archive or the first hide of a forget, touch one
document. Reads are
interactive: open SQL runs under a 5-second default statement timeout (open
query space §4.3), and the assured operations under their own configured
deadlines, for people and agents alike. Moving the work to the write side puts it where time is cheap,
and an index on the stored value makes the read proportional to the page.
The extra write work is bounded by what a change touches: one document's
mentions and evidence, one merge cluster.

Materialized views are not used for this. A scheduled refresh would keep
showing a forgotten document's contribution until the next refresh, which
breaks D48 and D159.

### 5.4 What may still be computed at read time

Three kinds of read-time computation remain:

- comparisons of stored, indexed values with the evaluation instant (§5.1),
  which may filter and sort;
- D142's query-dependent ranking scores (BM25 scores, vector distances for
  the request's own query), computed from indexed inputs over a bounded
  candidate set, which may sort that set; and
- display-only values on a returned row, not used to sort, filter or join,
  whose input cannot grow with the deployment: the rows of one document, the
  links of one claim.

Any aggregate whose input can grow with the deployment and whose result
only writes change (an entity's mentions, a fact's evidence lineages) is
stored, whether it is displayed or used to sort, filter or join. An
aggregate that the statement clock can change without a write (a count of
the facts current now) is not stored: it is evaluated with bounded work over
the indexed temporal inputs of §5.1.

## 6. Rule 3 — `memory_v1` stays the contract and becomes thin

- The views keep their names, columns, types, grains, keys and documented
  semantics. Customers see the same rows. Only definitions change: a view
  reads a stored value instead of computing it, and keeps only the per-row
  checks that are key lookups (the D48 template's join to the live lineage,
  D41's one evaluation instant).
- A changed definition rolls `surface_manifest_hash` and revalidates saved
  queries through the existing manifest contract (open query space §5 and
  §6). Because semantics do not change, this is not a `memory_v2`.
- An existing column may already carry the value a read needs:
  `entities_current.live_mention_count` is the count the console's "most
  mentions" order recomputes from `entity_document_mentions`. Storing it
  behind that column, and the console ordering by the column, fixes the read
  without a new column. Where no view exposes a value a supported read needs,
  for example a fact's latest evidence link time for the "recently linked"
  order, the engine adds it under the existing additive rule (open query
  space §3.2: a nullable column at the end of a view, or a new view), which
  rolls the manifest hash. Existing columns keep their meaning.

  > **Applied 2026-12-13 (ticket c096c716):** `facts_visible_history` gained
  > `claim_count_current` and `last_linked_at_current` at its end
  > (p9_84_0105), for the console's "most mentioned" and "recently linked"
  > orders. For now each is a lateral aggregate keyed by the fact, so a
  > sorted page still reads every visible fact's own evidence, as the
  > recorded order reads every fact. Storing both values under §5 (ticket
  > 2e7b8248) only changes the view's definition: the columns and their
  > meaning stay.
- `memory_v1` stays the public and semantic authority. The engine's assured
  operations keep consuming it (D83); their existing bounded internal
  lookups, such as archive annotation, are unchanged, and D89's prohibition
  on application code independently reconstructing counts or review state
  stays.
- **D89 clarified.** D89 forbids application code from reconstructing
  evidence counts or review state from base tables, so that no second,
  drifting authority appears in `QueryEngine`. A stored value maintained by
  the engine's write paths under §5.2, proven equal to the view definition
  and reconciled on a schedule, is part of that single authority, computed at
  write time. It is not application code reconstructing counts.

## 7. Rule 4 — a declared workload catalog, owned by the engine

### 7.1 What is in it

The catalog lists every supported read pattern:

1. the remember.dev console's supported statement shapes (UMC
   `web/src/lib/memory/memoryQueries.ts` and `memoryChoices.ts`), exported
   from UMC's Brain-checks suite A registry
   (`web/prod-checks/consoleStatements.ts`):
   - every item-detail statement (including the claim detail's second
     statement, the passage fetch `passageText`), and every label lookup for selected
     choices (`selectedMemoryChoices`) in every form the registry builds,
     including the lookup for a selected predicate and entity together:
     these read a fixed set of IDs, so the one-filter rule below does not
     apply to them;
   - the choice searches (`memoryChoiceSearch`), which page through the
     values a filter can take, as lists: each field with no term on the
     first and the next page, and with a term that matches nothing on the
     first page;
   - for each list, the default statement with every order, and every value
     of every filter alone with every order. The default statement is what
     a list sends with no control changed, built-in predicates included:
     documents newest first, excluding archived documents; claims current,
     reading `claims_live` and excluding claims of archived documents;
     observations
     by recording time and relations still believed, both excluding
     invalidated facts; entities by name. A filter
     is one control set away from its default. Its values are: for
     documents, each status choice, each date field with a lower bound, an
     upper bound or both, each file type and each tag mode with the role
     tags; for claims, the role document, and each time mode other than
     current with its dates (`at` with one date, `overlap` with a range,
     `history`); for relations, each validity mode, the role predicate (the
     filter takes the ID of a relation carrying it, `relation`) and
     the role entity; and for every list with text search, a term that
     matches nothing and one that matches most rows;
   - a next page for each distinct statement text among these, bound to one
     representative value with at least the floor of qualifying rows (§8.2;
     never the term that matches nothing),
     the same value at both sizes (values that differ only in a bound
     parameter share a statement text).

   The registry today samples representative cases and a few combinations;
   it grows to this coverage. The export contains the detail and label
   lookups, and the list and choice-search cases with at most one filter.
   Registry-only probes the console never sends (the statement that finds
   the heaviest document) are not exported;
2. the four assured operations — `resolve_entity`,
   `claims_and_sources_context`, `facts_context`, `combined_context` — with
   representative arguments, including each temporal mode and an
   entity-scoped call, and the other HTTP API reads the docs show (for
   example `GET /documents` or `POST /search/chunks`);
3. the documented examples: the shipped `examples.*` saved queries and every
   runnable read the docs site shows, in its guides and in its CLI, SDK and
   query-space references, except examples written to show a rejection or
   a wrong answer. Examples follow rule 1 like any supported read. A
   statement used only to learn the deployment ID from the result envelope
   reads one bounded row, not `count(*)` over a whole view; an example that
   aggregates the whole deployment is rewritten to a bounded scope (one
   entity, one document); a documented read that returns a whole collection
   that can grow with the deployment without paging (today `GET /forgets`)
   gains a page. Each such example
   is a rule 0 defect with a ticket until it is fixed, whether or not it
   fails the gates; `known_violations.json` lists it only for the pairs and
   gates it actually fails (§8.5).

**Combined filters.** The console's builders append each filter
independently, so one list can emit thousands of distinct statements (the
documents list alone combines a text term, three date fields with either or
both bounds, five status choices, fifteen file types, three tag modes, three
orders and a cursor). The supported shapes are each filter alone with every
order. A statement that combines two or more filters is best effort, like
ad-hoc SQL: an index can serve one filter together with the order, but the
intersection of independent filters can be rare in ways no bounded set of
indexes serves; it would take an index per combination. Such a statement
runs under the interactive limits, and a timeout shows as the deadline error
the console already handles.

The console is one consumer of the public query surface, not part of the
engine (`CLAUDE.md` Rule 3). Its statements are listed because they are known
real workload that any customer's agent could also send; the engine works and
is tested without it.

Customer SQL outside the catalog is best effort under the existing limits
(open query space §4.3). The public docs say so.

A new console screen, sort or filter, a new operation argument shape and a
new documented example are not done until the patterns §7.1 covers (for the
console: no filter or one filter, every order, next pages, details, label
lookups and choice searches) are in the catalog and pass §8.

### 7.2 Where it lives and what an entry holds

The catalog is package data of the query space
(`src/rememberstack/spine/query_space/workload/`), beside the `memory_v1`
manifest and the D48 deletion matrix, so the runtime can use it for §9. It
is JSON. Each entry has:

| Field | Meaning |
|---|---|
| `id` | Stable pattern ID: `console.<builder>:<variant>`, `operation.<name>:<variant>` (an assured operation), `api.<route>:<variant>` (another HTTP read, named by its route's endpoint name) or `example.<name>`. A next-page entry appends `:page2`. |
| `kind` | `sql`, `http` or `saved_query` |
| `sql`, `parameters` | for `sql`: the exact statement and its parameter list |
| `options` | for `sql` and `saved_query`: the execution options the request passes outside the statement, such as `max_rows` |
| `method`, `route`, `path`, `query`, `body` | for `http`: the HTTP method, the route template (an assured operation is `POST /operations/{name}`), and the values of its path parameters, query parameters and JSON body, each where the route expects them |
| `saved_query`, `parameters` | for `saved_query`: the example's name and parameters |
| `oracle` | for a cursor-paged `http` read: an SQL statement that returns the fixture's matching item IDs in the read's order (§8.3) |
| `next_page_of`, `page_by`, `page_size` | for a next-page entry: the first-page entry; for SQL keyset paging, the ID column that, with `sort_key`, continues the list, and the number of rows a page shows (the console fetches one more as lookahead); for an `http` read that pages by an opaque cursor, `page_by` is `cursor` and the entry binds the `next_cursor` the first response returned |
| `expect` | `rows` (at least one row or item), `more` (a list whose first page has its lookahead row, or for an `http` read a `next_cursor`, so a next page exists), `item` (a detail read: its item is present and carries the bound ID) or `empty` (a term that matches nothing) |
| `not_null` | columns that must be non-null in every returned row, for statements whose answer is a value rather than an item, such as the claim detail's passage fetch (`source_text`) |
| `boundaries` | the boundaries the result may disclose (a row cap, a truncation, a work-budget stop, `ann_scan_bound`); default none |

A parameter or argument is a literal, `{"role": "<name>"}`, or an array
whose elements are either (a role inside an array is substituted in place,
so the console's selected-label lookups bind arrays such as
`[{"role": "relation"}]`). A fixture role is a value the synthetic dataset
supplies (§8.2), such as `deployment` (the fixture deployment's ID),
`hub_entity` or `heaviest_document`. A page role is a value taken from the
first page's response: SQL next-page entries use `after_sort` and
`after_id`, filled from the last displayed row of the first page (row
`page_size`, not the lookahead row), and cursor-paged `http` entries use
`next_cursor`. Each `sql` entry's statement
hash, the hash of the normalized statement the executor computes before it
folds in parameter types, is computed when the catalog is loaded from the
SQL alone, so production can compute the same value; it is never stored.

### 7.3 Keeping the console's statements in sync

Console SQL stays in UMC. It is visible in the browser anyway, so publishing
it in the engine repository reveals nothing new.

1. UMC exports its statements to JSON with the fields above. The export calls
   each registry case's builder with placeholder IDs and replaces each
   placeholder with its role name, so the export contains no Brain data.
2. The engine keeps that export's entries, unchanged, in
   `src/rememberstack/spine/query_space/workload/umc_console.json`, together
   with any entry the deployed console still sends while a §7.4 change rolls
   out. Updating it is an ordinary engine pull request, whose author
   dispatches the growth test (§8.6).
3. A UMC CI check, run when the console's query builders or the registry
   change, regenerates the export and requires that every entry it contains
   is present, with the same content, in the engine's copy on
   `writeitai/remember-stack` `main`. A missing or changed entry fails the UMC
   change. An engine entry the console no longer sends is reported as a
   warning and removed in a later engine change.

This makes the order of work explicit: the engine accepts a console pattern
(and fixes the engine if the pattern needs it) before the console ships it.

### 7.4 When a fix changes a console statement

Some console statements aggregate across the deployment themselves, for
example sorting observations by a count of distinct evidence claims computed
in the statement. Making the views thin cannot fix those. The order is:

1. The engine stores the value and exposes it (§6). The console's statement
   does not change yet; it keeps its ticket and whatever known-violation
   entry it has (§8.5).
2. An engine pull request adds the console's new statement to
   `umc_console.json` as its own entry, exported from the UMC branch under a
   new variant ID. It must pass. The old entry stays, with its ticket,
   because the deployed console still sends the old statement, so it keeps
   its gate coverage and its telemetry group; its known-violation entry
   follows §8.5 like any other (a pair and gate it passes is removed at
   once).
3. UMC merges the console change once the engine release that exposes the
   value serves every Project; its sync check passes, since the new entry
   is in the engine's copy. Once that console change is deployed, the old
   entry is one UMC no longer sends (§7.3's warning), and an engine pull
   request removes it together with any known-violation entry it still
   has, and its ticket closes.

## 8. Rule 5 — test growth, not milliseconds

### 8.1 Sizes

| Pair | Small | Large | Runs |
|---|---:|---:|---|
| Reference | 10,000 documents | 100,000 documents | by hand, only when the owner asks |
| Pull request | 1,000 documents | 10,000 documents | by hand (the workflow's default) |

*Amended 2026-12-12 (owner):* both pairs run only when the `Read growth`
workflow is dispatched by hand (§8.6); the triggers below that describe a
pull-request lane, a nightly run and a release gate are not built.

Both pairs are ten times apart, so the same gate applies. The owner may raise
the reference size. The pull-request pair exists because the reference pair
takes hours and the pull-request gate must stay fast; it can miss a plan that
changes only at larger sizes, which the nightly run catches within a day and
the release gate before customers see it. The pull-request job is part of
the required `PR gate`, so it must keep that gate within its under-ten-minute
target (`design/operations/pr-ci-fast-gate.md`). 1,000 and 10,000 documents
are the starting point; if they do not fit, both shrink together, keeping
the ten-fold ratio. The reference pair is never shrunk.

### 8.2 The synthetic dataset

A deterministic generator builds one deployment database per size from a
fixed seed: the same seed and size produce the same rows. It writes base
tables directly with set-based SQL, makes no model calls and uses only
synthetic text. Real or customer data is never used.

**Fan-out per live document**, from the WriteIt Brain's aggregate counts of
2026-12-11 (analysis §7.2):

| Rows per live document | Ratio |
|---|---:|
| visible versions | 1.03 |
| sections | 8.8 |
| current chunks | 11.75 |
| current claims | 65 |
| mentions and resolution decisions | 149 |
| survivor entities | 42 |
| current aliases | 103 |
| entity × document rows | 49 |
| merge events | 7.5 |
| observations | 76 |
| relations | 13.3 |
| evidence links per fact | 1.0 |
| tag assignments | 2.0 |

**Shapes.** Most rows follow a skewed distribution with these fixed points.
Sizes and shares here and below are starting points; changing one is a
reviewed generator change.

| Role | Shape |
|---|---|
| `deployment` | the one deployment the fixture holds |
| `heaviest_document` | 400 claims at every size; no other document is larger |
| `typical_document` | 65 claims |
| `hub_entity` | mentioned in 25% of documents (the Brain's top entity), so its mentions grow with the deployment |
| `typical_entity` | mentioned in one document |
| `merged_entity` | merged into `hub_entity` through a chain of three redirects |
| `hub_observation` | an observation about `hub_entity` with evidence from 1% of documents |
| `relation`, `predicate` | the most recently ingested relation of `hub_entity`, and its predicate, one of 100; the console's predicate filter takes a relation's ID, so its entries bind `relation` |
| `tags` | two of 60 tags (the Brain has 7; 60 lets the tag list have a next page) |
| `claim`, `chunk` | the first claim of `heaviest_document`, and its chunk |
| `today` | a fixed instant after all synthetic data |

**States that the D48 and D41 filters must exclude**, as synthetic shares:
2% of documents archived, 1% forgotten and hidden but not yet swept (the
fail-closed case), 2.5% with a superseded earlier version, merged entities
at the Brain's ratio of about 18 merge events per 100 survivors (7.5 per
document against 42 survivors; each event absorbs one entity, so about 15%
of all entities are merged away), and facts with ended
validity and invalidated belief.

**Floors.** Every value bound to a next-page entry has at least 60
qualifying rows at every size, and at least `2 × page_size + 1` for an
entry with a larger page (a cursor-paged `http` read such as a documented
50-item document search needs 101), so a console SQL first page is full and
has its lookahead row, and a cursor-paged `http` read has two full pages of
matches: for example at least 60 archived documents, 60 documents
carrying both role tags, 60 relations of the role predicate and 60 of
`hub_entity`. A floor overrides a share above where the share would give
fewer rows (2% archived is 20 documents at 1,000). The generator asserts
every floor. The smallest size of a pair is at least the size at which the
floors fit, and the pull-request pair never shrinks below it.

**Vectors.** A fixed number of rows per embedded target (claims, chunks,
facts, entities) carries a deterministic 1,536-dimensional embedding: 10,000
per target, or every row of the target in the pair's small dataset if it has
fewer, and the same number at both sizes of a pair, spread uniformly. Full
vectors at 100,000 documents would be about 120 GB before indexes. The fixed
sample holds the ANN index's size constant between the two sizes, so the
gate tests the relational work around nomination (D142's confirmation and
eligibility joins), which runs against full-size data. The ANN index's own
work is not bounded by the candidate limit (D142) and stays under D142's
recall and latency qualification. The fixed sample also holds constant any
work proportional to the number of embedded rows, such as counting the
searchable rows; the gate cannot see that growth, so such work is found by
rule 0 reasoning (P1 search §8.6 records the one known case).

**Derived values.** The generator writes source rows directly, then derives
everything the write paths maintain (D54's cached counts, the search
projections and their text, monthly partitions, D180's stored values) with
the same SQL those paths and the reconciliation task run, applied set-wise.
It never writes hand-made approximations of derived values. It finishes with
`VACUUM (ANALYZE)`, and the parity check of §5.2 runs on the result. Both
sizes span the same number of monthly partitions, so the gate measures
growth with size (partition-probe overhead is outside this design, §14).

**Checks.** The generator records the row count and a checksum of every
base table it writes. The expected values for each size are checked in; a
run that differs fails, so nondeterminism or an unreviewed generator change
cannot pass silently. Every fixture role resolves to one value of its
declared shape: a row's ID for the row roles (including `relation`, which
the console's predicate filter takes), predicate text for `predicate`, two
tags for `tags`, an instant for `today`.

### 8.3 What is measured

The generator and the harness live in `benchmarks/read_growth/`, outside
the package, because they compose adapters. The harness runs each pattern
through the production code path: `QuerySandboxExecutor` for SQL, the
open-query facade's `run_saved_query` for saved queries (so registry
resolution and stored limits are part of the read), both with the
deployment-bound query role and the entry's `options`, and the engine's
HTTP API, called in process with the entry's method, route, parameters and
body as the SDKs and the CLI call it, for `http` entries, with the
deterministic test embedder. The measurement
server runs nothing else.

- **Outcome.** Before a run counts, its result must be the expected one: a
  successful result with rows as the entry's `expect` says, disclosing no
  boundary the entry's `boundaries` does not list (a read that stops early
  returns less work and must not pass as a fast one), and for a
  next-page entry a continuation that neither skips nor repeats rows (on the
  static fixture nothing moves between the reads). For console SQL keyset
  paging, the first page is full and the next page's first row is the first
  page's lookahead row. A cursor-paged `http` read, which D154 lets return
  a short or empty page with a cursor, is checked against the fixture's
  expected sequence, which its entry's `oracle` (an SQL statement run
  outside measurement) returns as item IDs in the read's order. The target
  is `min(2 × page_size, the oracle's row count)` items. The harness follows
  the cursor, at most 20 requests, until a whole response brings the
  collected items to at least the target; all collected IDs must equal the
  oracle's prefix of the same length. A response without a cursor while the
  oracle still has matches beyond the collected items, a non-null cursor
  that repeats one already seen, or reaching the request limit first fails
  the outcome. The measured statement is the read after the first page. A
  detail entry's item must be present and carry the bound ID; a wrapper row
  with no item fails. A
  timeout, a deadline boundary or the query role's temporary-file limit is a
  gate failure of that run (below): each is how a read whose work grows hits
  the limits production enforces. The executor reports the temporary-file
  limit as `resource_limit`, a code it also uses for a full disk, memory or
  connection exhaustion, so the harness counts it only when the server log
  shows the `temp_file_limit` error (SQLSTATE 53400) for that statement;
  any other `resource_limit` is "not measured". Any other
  outcome, another error, a quota refusal, missing rows or a missing cursor,
  is "not measured" and fails the run outright: it is a fixture or
  infrastructure fault, and an empty index or a refused read must never pass
  as a fast one.
- **Work run.** The server loads `pg_stat_statements` with `track = top`,
  `track_utility = on` and `track_planning = on`. The harness runs a pattern
  once to warm it and fill its roles, resets the statistics, runs it again and
  sums `shared_blks_hit + shared_blks_read` over every entry in the benchmark
  database except the harness's own measurement role. That covers every
  connection and role the read used: the executor's separate nomination
  statements, cursor `FETCH`es (utility statements whose counters include the
  cursor's execution), nested SQL-function work (counted in the top-level
  statement that called it) and planning. These are the counters
  `EXPLAIN (ANALYZE, BUFFERS)` prints, summed over the whole read. The work
  run uses a benchmark limits profile, available only to the harness: the
  interactive limits with a 120-second statement timeout, operation
  deadline and transaction timeout (raising every shorter per-path limit,
  such as the graph path's transaction timeout, to the same 120 seconds),
  graph SQL included, and no quota, so the work of a slow pattern can still
  be counted. The latency run keeps every production per-read limit; its
  principal is only exempt from the rate quota (below). A pattern that exceeds 120 seconds or the
  temporary-file limit fails the growth gate as "work above the cap", with
  no work number recorded.
- **Plans.** During the work run the server also loads `auto_explain`
  (`log_min_duration = 0`, `log_analyze`, `log_buffers`,
  `log_nested_statements`, JSON), so the plans of the statements actually
  executed, including the executor's rewritten bridge statement, are kept
  for diagnosis. The executor's public explain path, which substitutes
  placeholder rows for the bridge, is not used.
- **Latency run.** At the large size of the reference pair, with
  `auto_explain` off and the production interactive statement limits
  unchanged, the harness times 20 executions and takes the 95th percentile
  (nearest rank). The per-principal rate quota (statement-seconds per
  minute) is disabled for the harness's principal: it limits how often a
  principal may read, not how long one read takes, and twenty slow samples
  in a row would otherwise exhaust it. A timeout, a deadline boundary or a
  confirmed temporary-file limit (as in the outcome rules) in this run fails
  the time gate as "over the deadline"; any other `resource_limit` is "not
  measured".

The CI PostgreSQL start script preloads only the engine's own extensions
today; the read-growth jobs add these two libraries to their server.

### 8.4 The gates

| Gate | Condition | Applies to |
|---|---|---|
| Growth | work at the large size ≤ 2 × work at the small size | every pattern, both pairs |
| Time | p95 at the large size ≤ 1,000 ms | every pattern, reference pair |

A bounded pattern's work is nearly constant; B-tree lookups gain at most a
level between sizes, so 2× allows logarithmic growth while a linear pattern
grows about tenfold. The time gate is secondary and generous because shared
runners are noisy: 1,000 ms is 20% of the 5-second interactive deadline,
leaving room for network, concurrency, slower hardware and customers larger
than the reference.

### 8.5 Known violations

`src/rememberstack/spine/query_space/workload/known_violations.json` maps a
pattern ID to the Board ticket that tracks its fix, and the pairs and gates
it fails. A listed pattern that fails a listed gate in a listed pair does not
fail the run, whether it failed by measurement or by timing out. Any other
failure does, and a "not measured" outcome is never listed. A listed
pattern that now passes a gate its entry lists for the pair being run also
fails the run until that pair and gate are removed from the entry, so fixed
entries cannot linger, and a pass in one pair never trips over a failure
still recorded for the other. Rule 0 defects that pass the gates
numerically are tracked by their tickets, not in this list.

The first baseline runs both pairs and creates the list. Afterwards fixes
remove entries, and an entry is added only with the owner's approval and a
ticket: for example when the pull-request pair or a generator change reveals
a failure that already exists on `main`. A failure a pull request introduces
is fixed in that pull request. A new pattern must pass.

### 8.6 When it runs

*Amended 2026-12-12 (owner):* `.github/workflows/read-growth.yml` has only a
`workflow_dispatch` trigger, runs on GitHub-hosted `ubuntu-latest`, and
defaults to the pull-request pair; the reference pair runs only when the
owner asks. The table below is the original plan and is not built: no
`changed-scope.sh` output, PR-gate lane, nightly schedule or release check.

| Trigger | Pair | Effect |
|---|---|---|
| A pull request changing a read-affecting path (below) | pull-request pair; growth gate | a hard lane of the required `PR gate`: `.github/ci/changed-scope.sh` gains a read-growth output, and the PR gate requires the job when it is selected, as it does for Quality and Unit |
| Nightly on `main` | reference pair; growth and time gates | failures alert like other nightly failures |
| Release | reference pair; growth and time gates | the release workflow's publish jobs depend on a job that takes the newest completed reference run on the release's `source_sha` or on an ancestor of it with no read-affecting path changed since. That run must have passed; an older pass never overrides a newer failure. Without such a run, the job runs the reference pair on `source_sha` |

Read-affecting paths are one rule in `.github/ci/changed-scope.sh`, shared by
the pull-request selection and the release check: any change under `src/`
except `src/tests/` (the engine and the shared package `src/remember/`,
whose modules such as `retrieval.py`'s default candidate depth and database
budget the engine's reads use); the dependency inputs (`pyproject.toml`,
`uv.lock`), since libraries such as `pglast` produce the SQL the sandbox
runs; the PostgreSQL image and server configuration (`Dockerfile.postgres`,
`.github/ci/start-postgres.sh`); the docs site's pages with runnable reads;
the catalog, the generator and the harness; and the read-growth workflows
and the CI inputs that set up their runs (`.github/workflows/` files that
run the read-growth jobs, `.github/ci/` helpers they call), so a pass
measured under an earlier configuration is not reused. A whole-source rule rather than
a list of modules: supported reads reach into many packages (query space,
eligibility, tags, processing layers, graph SQL, operation dispatch, the P1
adapters, and even worker modules, whose version constants the readiness
read selects on), three review rounds each found another one a list had
missed, and a new module is covered without anyone remembering to add it.
The cost is that the pull-request job also runs on source changes that
cannot affect a read.

The repository is public, so its jobs run on GitHub-hosted runners (free for
public repositories; the writeitai self-hosted pool refuses them). The
reference job's disk, memory and time are measured when it is built and
recorded here. If it does not fit a GitHub-hosted runner, a paid larger
runner or a UMC-side job on the private pool is an owner decision. The scale
is not reduced to make it fit.

Each run publishes a JSON report and a Markdown summary: per pattern, the
work at both sizes (or "above the cap"), the ratio, the p95 (or "over the
deadline"; not measured in the pull-request pair), the verdict and any
known-violation ticket.

## 9. Rule 6 — production telemetry backstop

Synthetic data cannot anticipate every shape of real data, so production
watches the same patterns:

- **What production can tell apart.** An SQL read is recognised by its
  statement hash (§7.2), which the executor already computes; catalog entries
  that share it (the same statement bound to different values, such as a
  term that matches nothing and one that matches most rows) form one
  telemetry group, named by the smallest entry ID among them. A
  saved query is recognised by its namespace and name where the open-query
  facade runs it. Both keep these keys when they arrive over HTTP
  (`/query/sql`, `/query/saved/...`), so other SQL sent to the same route
  never joins a catalog group. Any other HTTP read is recognised by its
  route, so its variants
  form one group: `operation.<name>` for an assured operation,
  `api.<route>` for any other. No SQL text or parameter value is kept or
  sent.
- **Summary.** Each engine process keeps, per deployment and group, two
  counters for the current hour: reads, and reads slower than 2,500 ms. SQL
  reads use the existing `elapsed_ms` of each `QueryResult/v1`; saved
  queries are timed by the facade's wall time, which includes registry
  resolution as the harness measures it; other HTTP reads, which report no
  elapsed time today, are timed where their route handles the request.
  The nearest-rank p95 exceeds 2,500 ms exactly when more than 5% of the
  hour's reads do.
- **Alert.** When the hour closes, each over-budget deployment and group
  logs one ERROR with the stable code `read_pattern_over_budget` (D158),
  carrying the group, the two counts and the deployment ID, and the counters
  are discarded. 2,500 ms is half the 5-second deadline.
- **Per process.** Each process judges its own share of a deployment's reads.
  With several processes, one can alert on a slow read that a
  deployment-wide p95 would absorb. A false alert costs a look at a pattern
  that was slow at least once; combining counts would need shared state
  across processes, which a backstop to the synthetic gate does not
  justify.
- **Delivery** is the operator's (D158). A self-hoster's handler receives the
  whole record. remember.dev's production error reports send the stable code
  in metadata detail and never customer identifiers such as the deployment
  ID (UMC D107); sending the group, a fixed catalog identifier, is a UMC
  change made with this delivery.

UMC's WriteIt Brain checks (`docs/operations/brain-checks.md` in UMC) stay
the post-release smoke test on real data.

## 10. Rule 7 — part of "done" and of review

Every pull request that adds or changes a read, a view, a migration or a
stored value is reviewed against rules 0–2. `CLAUDE.md` Rule 5 makes this a
standing review duty in this repository; UMC's working agreement does the
same for the console. A reviewer asks:

1. Does any supported read, by construction, do work that grows with the
   deployment (§3's signs)?
2. Is every new sort, filter and join served by an index, and every new list
   whose size can grow with the deployment keyset-paged (rule 1)?
3. Does every new stored value meet §5.2, with its parity tests and
   reconciliation?
4. Is every new console statement of a shape §7.1 covers, operation shape or
   documented example in the catalog, passing §8?

## 11. Failure and recovery

| Situation | Behavior |
|---|---|
| A pattern fails a gate in a dispatched run | The run fails; fix the read or the engine. A known-violation entry needs the owner's approval. |
| The generator or harness cannot run (disk, timeout, generator error) | The job fails. It never reports a pass it did not measure. |
| A stored value drifts in production | Reconciliation repairs it and logs `stored_value_drift`; the write path is fixed as a bug. |
| A pattern's hourly p95 exceeds 2,500 ms in production | `read_pattern_over_budget` is logged; the pattern gets a ticket and, if the synthetic dataset missed the shape, the dataset gains it. |
| A forget hide must update many stored values | The hide transaction is longer, bounded by the document's own mentions and evidence. Correctness is unchanged; D159's sweep is unchanged. |

## 12. Security and data

- No new access to private storage. Stored values live in the private
  schema; views read them as the view owner, exactly as they read base
  tables today. A new `memory_v1` view gets only the grants every public
  view gets under the existing contract (owner, and `SELECT` for the query
  role); the query role is never granted private tables.
- Telemetry carries telemetry groups, counts and the deployment ID, never
  SQL text or parameter values; the hosted runtime forwards no deployment ID
  (§9).
- The catalog contains the console's SQL, which the browser already exposes,
  and no data. The synthetic datasets contain no real or customer data.

## 13. Costs

- **Writes.** Each change also updates the stored values it affects, bounded
  by the change. Paid model work is unaffected (`CLAUDE.md` Rule 4).
- **Storage.** Stored values add a few columns and small tables.
- **CI.** Both pairs run only when dispatched by hand (§8.6), on
  GitHub-hosted runners, free for this public repository; the reference
  pair takes hours and runs only when the owner asks. Releases do not wait
  for it.

## 14. Non-goals

- Guarantees for arbitrary customer SQL outside the catalog, including
  console statements that combine two or more filters (§7.1).
- Partition-probe overhead. D153 accepts linear monthly-partition probes for
  UUID lookups without a partition coordinate (D23's D153 amendment). That
  overhead grows with how many months a deployment retains, not with how
  much it holds, so it is outside this design and stays under D153's own
  measurement.
- Materialized views, result caches in front of the engine, a longer
  deadline, `security_barrier` or row-level security as performance tools
  (analysis §5).
- Changing what any `memory_v1` view means.

## 15. Relationship to other decisions and work

Where an earlier design prescribes how a supported read executes and that
execution grows with the deployment, this design governs the execution and
the earlier design's semantics stay binding. The designs below are marked
in place because they were known at acceptance; rule 0 review and the
baseline (§8.5) find further cases, and each is marked when its fix lands.

- **D48, D41, D54, D159** — unchanged in meaning; §5.2 is how stored values
  respect them. D159's statement that forget takes no lock beyond the
  lineage row lock is amended: the hiding transaction also updates, and
  locks, the stored values that depend on the document (archive and forget
  design §3.2).
- **D89** — clarified in §6.
- **D149** — read-time pruning of unrequested statistics stays a valid
  optimization; it is no longer the scaling strategy for values that reads
  sort, filter or join on.
- **D153** — its rejection of persisted activity flags and visibility
  projections and its read-time counts no longer bind where rule 1 needs
  stored values; its eligibility, provenance, partition-probe and
  correctness boundaries stay.
- **D163** — its per-row recursive survivor walk is replaced by the stored
  survivor mapping of [D181](entity_survivor_mapping_design.md) under §5.2;
  evidence-first eligibility stays.
- **D154** — already requires keyset pagination for browse lists.
- **D142** — its ranking, completeness and ANN qualification stay; its read
  paths are catalog patterns and pass §8.
- **D181** — the [stored entity survivors](entity_survivor_mapping_design.md),
  this design's first stored value. Draft PR #820 had proposed it behind a
  measured-miss trigger; rule 0 replaced that trigger. D181 also adds the
  `reconcile_stored_values` stage that runs §5.2's reconciliation for every
  stored value.
- **Board tickets T2 `c096c716`, T3 `c62a80c2`, T4 `7af9a852`** — instances
  of rule 1 violations on the console. The baseline links them rather than
  filing duplicates, and `known_violations.json` records them only for the
  pairs and gates their patterns actually fail (§8.5); a production defect
  stays ticketed even if its synthetic pattern passes.
