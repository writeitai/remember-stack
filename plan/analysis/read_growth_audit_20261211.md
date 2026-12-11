# Read growth audit: which supported reads grow with the deployment

*Analysis, 2026-12-11. Non-binding. It applies the rules of
[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment)
and the [read performance design](../designs/read_performance_design.md) to
the supported read patterns on `main` at 6005be47d (v0.22.31). The Board
tickets named here (all tagged `read-performance` in project `remember`)
track the fixes. This note records why each pattern is or is not bounded,
so that a reader can check the reasoning. Its fix suggestions are not
designs: a fix that stores a value gets its own short design under D180 §5.2.*

## 1. Terms, scope and method

Terms used below:

- **UMC** is `writeitai/ultimate-memory-cloud`, the managed-cloud repository
  that holds the remember.dev console.
- **The Brain** is WriteIt's own production deployment (40 documents). A
  read-only key kept for production checks can `EXPLAIN` statements on it.
- **T2, T3 and T4** are the Board tickets for three slow console screens:
  - T2: the observation list sorted by mentions or last update;
  - T3: an entity's detail page;
  - T4: the detail page of the document with the most claims.
- **`LATERAL`** marks a subquery that is evaluated once per row of the
  table before it, and may use that row's values, like a lookup.
- **CTE** is a named subquery in a `WITH` clause. `MATERIALIZED` makes
  PostgreSQL evaluate it separately: filters from the rest of the statement
  do not reach inside it. PostgreSQL can stop producing its rows once the
  consumer has enough, but a sort or aggregate inside it must finish first.
- **ANN** (approximate nearest neighbour) search finds the stored vectors
  closest to a query vector through an **HNSW** graph index. **BM25** is the
  keyword relevance score of the full-text index.
- **Keyed** means PostgreSQL finds the needed rows through an index, using
  a value it already has, instead of computing the whole table or view and
  then matching.
- **Bounded** means the work is proportional to the page, or to one
  document, rather than to the deployment (D180 rule 1). **Grows** means the
  work grows with the deployment by construction. **Grows with a hub** means
  it grows with the size of one entity, fact or document whose share of the
  deployment can grow: D180 rule 1.3 treats that as growth too.

D180 rule 0 says a supported read whose work grows, by construction, with
the size of the whole deployment is a defect now. This audit asked that
question of the supported read patterns of design §7.1:

1. the console's statements: the 88 cases of the Brain-checks suite A
   registry in UMC (`web/prod-checks/consoleStatements.ts`, built from
   `web/src/lib/memory/memoryQueries.ts` and `memoryChoices.ts`), next
   pages included;
2. the four assured operations (`resolve_entity`,
   `claims_and_sources_context`, `facts_context`, `combined_context`) and
   the engine's other documented HTTP reads;
3. the shipped `examples.*` saved queries and the runnable reads on the
   docs site.

The method was growth reasoning from the SQL and the schema, checked in
three ways. Measurement here confirms the reasoning; it does not decide
whether something is a defect (D180 §3).

1. **Plans on real data.** `EXPLAIN` (estimates only, no `ANALYZE`) of all
   88 console statements on the Brain, one at a time, through the
   read-only key. Plans hold no row data. The registry's seed probe, which
   finds the document with the most claims for T4, ran the same way. On 40
   documents the planner prefers sequential scans, so these plans show
   *which* relations a statement computes without a key. They do not show
   which index the planner would choose at scale. Two T4 variants were also
   timed on the Brain with count-only statements.
2. **Plan-shape tests.** These ran on a local PostgreSQL 18.7 with every
   migration applied, using small synthetic temporary tables (100,000–400,000
   rows) and `EXPLAIN ANALYZE`. Running a test again with hash and merge
   joins disabled shows whether a keyed path exists at all, independent of
   costs.
3. **Code reading** of:
   - the latest view definitions (`spine/query_space/source_definitions.py`
     collects them from the migrations);
   - the index catalog of the migrated schema;
   - the code paths of the operations and HTTP routes.

   Rows marked *to verify* come from code reading by delegated readers that
   was not re-checked.

The synthetic 10,000/100,000-document growth harness of D180 §8 did not
exist yet. Each fix measures before and after with it, or with the smallest
local synthetic setup that shows the growth, as UMC #1648 did (§3).

## 2. The causes

Most unbounded patterns trace back to a few causes. Each subsection explains
one with an example.

### 2.1 The sandbox's forced join order cuts keys off from inner-joined views

Every `/query/sql` statement runs with `join_collapse_limit = 1` and
`from_collapse_limit = 1` (`surfaces/query_sandbox/executor.py:1156`).
These settings were added in #211 because, at the time, planning the deeply
stacked graph-edge views exhausted resources. They make PostgreSQL join
tables in the order and nesting the SQL is written, and plan each view's own
joins as a separate unit.

What still works under these settings:

- A **constant** filter on a view's column reaches the view's tables. For
  example, `documents_live WHERE doc_id = $1` reads `documents` by its key.
- PostgreSQL also passes constants along chains of equalities. If a
  statement fixes `c.doc_id`, the joins `ch.doc_id = c.doc_id` and
  `vv.doc_id = ch.doc_id` carry that value into the joined views.
- A key from another table reaches a view written as the right side of a
  `LEFT JOIN`, or one referenced through `LATERAL`.

What stops working: a **join key** from another table cannot reach the
tables of a view that is **inner-joined** and has more than one table. PostgreSQL
builds a keyed path into a join of several tables only when an outer join or
a `LATERAL` reference forces the join order (`add_paths_to_joinrel` in
`optimizer/path/joinpath.c`, which collects these as `param_source_rels`).
Under the default settings it does not need such a path: it joins the
outside table directly to the right table inside the view. The collapse
limits forbid that order but add no constraint that would allow the keyed
path. So the view is computed whole, then matched.

Two exceptions keep this from being a blanket rule:

- a nested loop may take a keyed path whose key comes partly from its outer
  side and partly from elsewhere (PostgreSQL's "star schema" exception in
  the same function);
- PostgreSQL removes a `LEFT JOIN` whose columns are unused and whose key
  is unique (`optimizer/plan/analyzejoins.c`), which can shrink a view to
  one table.

So whether a statement loses a key is read from its plan. The reproductions
and plans below are the evidence; the SQL is in the appendix.

A reproduction used a three-table view of 200,000 rows, inner-joined on two
key values:

- under the default limits, PostgreSQL made two index lookups per table;
- under the sandbox limits, it built all 200,000 rows;
- with hash and merge joins disabled, it still built all 200,000 rows,
  using a nested loop: no keyed path existed.

A constant filter on the same view used index lookups under both settings.

Where this hits: `claims_visible_history`, the view `claims_live` is built
on, inner-joins `document_versions_visible` (versions inner-joined to
documents) and `documents_live` on keys from `chunks`. A plan of
`claims_live WHERE claim_id = $1` on the migrated schema, under the sandbox
settings with hash joins, merge joins and sequential scans disabled, shows:

- `document_versions_visible` is computed whole: every live document of
  the deployment, then each one's versions, matched to the claim's chunk by
  a join filter rather than a key;
- `documents_live` is not: join removal reduces it to `documents`, which
  is read by its key.

Under the default limits with the same settings, the plan read the claim
through `ix_claims_current` by `deployment_id`, with `claim_id` as a filter
(on empty tables the planner preferred that index to the claim's primary
key). It then read every other table by key from the claim's document. So
the plans show what the sandbox limits cut off. Whether a claim's detail is
bounded under the default limits is verified on data in `0487689d`. A statement scoped to one document by a
constant `doc_id` is keyed under the sandbox settings too, because the
constant travels along the equalities.

Restoring the default limits did not raise planning time for the console's
statements: the slowest planned in 199 ms under the sandbox settings and in
203 ms under the defaults. Retrieval already dropped the same overrides for
the same reason
([retrieval work amplification](retrieval_work_amplification_20261106.md)).
Planning time for the examples, the docs statements and the
Cypher-compiled statements is checked under ticket `0487689d`.

### 2.2 A join key cannot enter a UNION ALL arm that is itself a join

PostgreSQL turns a `UNION ALL` whose arms are each one plain table into an
"append" of those tables, and can then use a join key in every arm.
An arm whose `FROM` joins two or more tables cannot be turned into an append
member (`is_safe_append_member` in `optimizer/prep/prepjointree.c`). It
stays a subquery, and an ordinary join condition cannot be passed into it.
A constant filter still reaches it, and so does a key that the SQL writes
into the arm through `LATERAL` or a correlated subquery.

This holds under the default settings too. In a reproduction, a 4-row key
join into a union of a joined arm and a plain arm built all 400,000 rows of
both arms, also with hash and merge joins disabled. The same union
referenced through `LATERAL`, with the key in each arm, made four one-row
lookups per arm.

Three engine views join on such unions by key (latest definitions in
`p9_48_0069_shared_eligibility.py`, `p9_55_0076_archive.py`, which keeps the
union of `v_memory_fact_source_qualified` and changes its review predicate,
and `p9_09_0030_fact_authority_performance.py`):

- `v_memory_fact_source_qualified`, behind every fact view, decides whether
  a fact has visible evidence. It joins evidence to
  `claims_visible_history UNION ALL v_memory_claim_carried_periodised`, and
  both arms are joins.
- `v_memory_fact_claim_live`, behind `fact_claim_evidence_live` and
  `evidence_lineage`, joins on a union of current and carried claims of the
  same kind.
- `evidence_lineage` joins the fact view by `(fact_kind, fact_id)`, and the
  fact view's relation and observation arms are joins too.

These shapes allow deployment-wide work. Whether a given statement does it
depends on its plan. In the Brain plan (estimates) for T4's list of one
document's facts, the statement computes the visibility of every fact:
- it scans all 1,981 entities to resolve the fact endpoints' survivors;
- it scans all 3,055 observations;
- it scans all claims.

On the Brain, a console variant of T4 that checks visibility per evidence
row through `fact_claim_evidence_live` (as #816 does) hit the 5 s timeout
(5.1 s), against 1.4 s for the current statement. Why it is slower was not
established. Ticket `aa12eb1e` rewrites the checks so the key reaches each
arm. Whether T4 is then bounded by the document is a hypothesis: the fact
endpoints' survivor checks (§2.3) and evidence counts (§2.4) remain.

### 2.3 Entity IDs in the views are computed per row

When two entities are merged, readers must see the surviving one.
`v_memory_entity_survivor` finds it by walking the merge chain recursively.
Every entity column that resolves merges is the output of that walk, for
example:

- `subject_entity_id` and `object_entity_id`;
- `resolved_entity_id`;
- `entity_document_mentions.entity_id`.

Columns that keep the stored ID, such as `entities_current.entity_id` and
`entity_aliases_current.source_entity_id`, are not walked.

An index finds stored values. It can find a merge seed or a stored entity
ID, and since migration p9_56_0077 a walk can start from a known seed. It
cannot find the rows whose *walked* value is X. A filter such as "facts about
entity X" therefore walks every candidate row's chain unless another
restriction narrows the rows first. Storing the survivor (`853e1e5b`) lets
an index find those rows. A page of them also needs an access path in the
requested order within the survivor's group; otherwise a hub's rows are
still sorted whole (`cbfbdbf1`).

Example: in the Brain plan for an entity's detail (T3), listing one
entity's names sorts all 4,132 aliases in the deployment.

The remedy is a stored survivor mapping, kept in the same transaction as
every merge, unmerge and forget, plus scheduled reconciliation (D180 §5.2).
That is the work of draft #820 and design ticket `57e00b9c`. Ticket
`853e1e5b` lists the read patterns the mapping must make keyed.

Listing a hub's facts or mentions in time order still grows with the hub
unless an index supplies that order per member, merged across the group's
members (`cbfbdbf1`). Storing the survivor on the rows helps only together
with an index on the survivor and the page order.

### 2.4 Values that only exist after counting

Some values that reads sort on or show come from counting rows across the
deployment:

- an entity's live mention and document counts;
- a fact's evidence counts and its newest evidence time;
- the set of predicates in use.

No index can serve a sort on them. The console's entity list counts every
mention in the deployment on every page. The observation list's "mentions"
and "last updated" sorts (T2) count all live evidence before showing 50
rows. Counting for one row is not bounded either when the row is a hub:
an entity mentioned in a quarter of all documents (D180 rule 1.3).

Stored counts (tickets `b1f733ee` for entities, `2e7b8248` for facts) must
keep today's meaning exactly. The design for each must cover:

- **Visibility.** Forget, archive and unarchive change the stored value in
  the same transaction, so a forgotten document stops counting immediately
  (D48).
- **Counting rule.** D54 counts distinct lineages per stance, not rows.
- **Time.** A stored value never depends on the evaluation instant (D180
  §5.1). The console's T2 values qualify. They count claims in
  `fact_claim_evidence_live`, whose inputs change only on writes. Its
  carried-claim branch reads the stored `periodised` flag, which
  `refresh_document_version_scope` computes at write time with
  `'infinity'`, and checks for a qualifying occurrence. None of the views
  behind it reads a clock. `evidence_total` in the context operations
  (`surfaces/query_engine.py:6424`) does not qualify. It is counted after
  the request's scope filter (`core/text_scope.py:337`), and in `current`
  mode that filter compares declared version periods with the evaluation
  instant. A period can start or end without a write. So that count stays
  a read-time comparison of stored inputs with the instant. It is bounded
  by one fact, and grows with a hub fact.

The predicate picker must keep its meaning: a predicate is offered while at
least one visible relation uses it. Predicates already live in the
`predicates` registry (`relations.predicate` has a foreign key to it). But
the registry is not that set:
- extraction can register a free-text `other:` predicate before any
  relation uses it (`spine/fact_catalog.py:304`);
- a forget hides a relation at once, but the sweep prunes unused registry
  values only later (`spine/forget.py:1042`).

Paging the registry by label and keeping each value only while an
`EXISTS` finds a visible relation is not bounded either:
- the page can walk arbitrarily many unused labels before it fills;
- one probe can walk many hidden relations of one predicate.

The bounded read needs an indexed set of the predicates that have a visible
relation. If that membership is stored, it changes in the transaction that
changes visibility, so a predicate leaves the picker as soon as its last
visible relation is hidden (D48). Ticket `cf6e635e` chooses the shape.

### 2.5 Orders and filters without a usable index

These need an index or a query rewrite, not stored data. "Fixes" here are
directions, each confirmed by measurement:

| Pattern | Missing piece | Ticket |
|---|---|---|
| Lists ordered by `ingested_at` (facts, claims), entity name or `updated_at`, picker labels | an index on the sort key | `dbc2abc5` |
| `support_state`: an `EXISTS` on `review_queue` by `candidate->>'fact_id'` | any index on the fact key | `4eb3ef75` |
| Document filters on latest-version status, archive state, file type, tags, version dates | stored or indexed filter values | `3a07bca8` |
| Operation document filters on `document_metadata` by `doc_id`, date, language | indexes | `4f2fc99b` |
| `ILIKE '%term%'` on names, labels, titles | a trigram index on the searched column; the existing ones cover `normalized_name`/`normalized_lemma`, which the console does not search | `4332fb24` |

A trigram index finds the rows that contain a term of three or more
characters. It does not bound every search:

- shorter terms cannot use it;
- a common term matches a large share of rows;
- when the list is ordered by something else, all matches are sorted
  before the page is cut.

The trigram ticket therefore also defines the bounded shape: a minimum term
length, plus a match cap with an honest "more than N" signal, or a
relevance order the index can supply.

### 2.6 Other causes

- **LIMIT applied last.** Some operation statements build and sort a set
  that grows with the deployment or a hub, and only then cut it to k
  (`c930993e`).
- **Whole-deployment views.** `changes_visible` and
  `page_evidence_visible` begin with a `MATERIALIZED` CTE over the
  deployment. `entities_live`, read by every graph hop, has materialized CTEs
  over every entity's provenance (`10003149`).
- **Entity-scoped ranking over a hub.** Context operations scoped to
  entities first count the scope's rows, up to a 50,000-row budget plus one
  (`adapters/postgres_p1.py:1619`):
  - under the budget, they enumerate and rank the whole scope, so the work
    grows with the hub;
  - over it, they refuse with `entity_scope_too_broad` before ranking.

  An unanchored `facts_context` scopes a second channel to its top 20
  profile entities. One hub among them makes a plain question refuse
  (`4f11e959`).
- **Layer-state probe before a read.** On deployments with processing
  layers configured, every `/query/sql` statement and `EXPLAIN` checks layer
  state before planning (`_gate_layers`, `surfaces/query_sandbox/executor.py:710`).
  So do engine layer admission for claim search and the assured operations
  (`layer_states_on`, `spine/processing_layers.py:546`). That check can read
  every open gap on an archived document (§4, `212997aa`). Every "bounded"
  verdict for those reads assumes few archived gaps.
- **ANN exhaustion proof.** When a vector cursor runs out, the engine counts
  the whole searchable table (`ef32fd87`).
- **Time-scoped claim browsing** computes the in-scope version set of every
  document (`74d8c51e`).
- **Document search** sorts on per-document computed keys and groups every
  match before its limit (`ac8fa40a`).
- **Search indexes over every version.** Claim and chunk search indexes keep
  every version. The served-version filter runs per candidate, so the
  share of wasted candidates grows with the number of versions until the
  fixed work budget cuts the result short (`10c4c282`).
- **An unindexed `OR`.** Relation transcripts match an unindexed column and
  scan the whole adjudication log (`8de65b38`).
- **An aggregate where an `EXISTS` would do.** `fact_in_scope_support`
  aggregates all of a fact's evidence before deciding (`08dc74e2`).
- **Unpaged lists.** Lists without a cursor or a usable index order: fact
  hydration, section history, incoming references, `GET /forgets`
  (`9d3534d6`).
- **Documented examples** that count or group whole views (`8dc6ef52`). One
  example is also wrong: it filters `facts_as_of` output after the
  function's built-in `LIMIT 200` (`c696af9d`).

Outside D180: lookups by ID in monthly-partitioned tables (`chunks`,
`mentions`, `resolution_decisions`, `chunk_claims` and two more) probe
every partition. That cost grows with how many months a deployment keeps,
not with how much it holds. D180 §14 leaves it to D153.

## 3. Console statements

"Today" is the state on `main` at 6005be47d, plus UMC #1648 where noted.
"After" is the expected bound once the listed tickets land. It is
confirmed by measurement in each fix. Case names follow the suite A
registry; a family row covers its `:page2` variants. Rows marked *best
effort* combine two filters: under D180 §7.1 they are outside the supported
shapes and are listed for completeness.

| Case family | Today | Why | After | Tickets | Rung |
|---|---|---|---|---|---|
| `documentSearch:default`, `sort=oldest`, `date=uploaded*` | bounded since UMC #1648, except under archive skew | the deployment equality lets `ix_documents_inventory_order` supply the order; at 100,000 synthetic documents the first page went from 2,263 ms to 1.3 ms, and work from 10k to 100k documents grows 1.24×. The index excludes deleted documents but not archived ones, so a long run of archived documents at the head of the order is walked | bounded | `3a07bca8` (archive state) | index |
| `documentSearch:sort=name` | grows | no index on the name order | bounded | `dbc2abc5` | index |
| `documentSearch:term=*` | grows | no trigram index on title or URI | bounded for the shape §2.5 defines | `4332fb24` | index, query shape |
| `documentSearch:status=*`, `date=published*`, `date=modified*`, `type=markdown`, `tags=*` | grows when matches are rare | filters on derived or unindexed values while walking the upload order | bounded | `3a07bca8` | stored value, index |
| `documentSearch:date=*+status=*` | best effort | two filters | — | — | — |
| `claimBrowse:time=current` | grows | no claim `ingested_at` index; `document_versions_visible` computed whole (§2.1) | bounded | `dbc2abc5`, `0487689d` | index, config |
| `claimBrowse:time=at\|overlap\|history` | grows | `versions_in_scope` without `doc_ids` computes every document's scope set | bounded | `74d8c51e`, `dbc2abc5` | query shape, index |
| `claimBrowse:time=current+document` | bounded by the document | one filter (role document); the constant `doc_id` keys every table under the sandbox settings (§2.1); the document's claims are sorted | bounded by the document | — | — |
| `claimBrowse:time=at\|overlap\|history+document` | best effort | two filters (time and document) | — | — | — |
| `entitySearch:sort=name\|updated` | grows | the counts CTE covers the deployment on every page; no name or `updated_at` index | bounded | `b1f733ee`, `dbc2abc5` | stored value, index |
| `entitySearch:sort=mentions` | grows | sort on a mention aggregate | bounded | `b1f733ee` | stored value |
| `entitySearch:term=*` | grows | no trigram index on `canonical_name`/`alias_text`; the alias branch filters on a survivor | bounded for the §2.5 shape | `4332fb24`, `853e1e5b`, `b1f733ee` | index, stored value |
| `factSearch:observation:sort=recorded` | grows (1.1–1.7 s on 40 documents) | no `ingested_at` index; the claim union is built (§2.2); the `support_state` probe scans | bounded | `dbc2abc5`, `aa12eb1e`, `4eb3ef75` | index, view shape |
| `factSearch:observation:sort=mentions\|updated` (T2) | grows (timeout) | sorts on an evidence aggregate over the deployment, plus the above | bounded | `2e7b8248` + the above | stored value |
| `factSearch:*:term=*` | grows | no trigram index on statement, label or predicate; subject and object names filter on survivors | bounded for the §2.5 shape | `4332fb24`, `853e1e5b` + the above | index, stored value |
| `factSearch:relation:time=*` | grows | as `sort=recorded` | bounded | `dbc2abc5`, `aa12eb1e`, `4eb3ef75` | index, view shape |
| `factSearch:relation:predicate` | grows | a common predicate's relations sorted without `(predicate, ingested_at)` | bounded | `dbc2abc5`, `aa12eb1e` | index |
| `factSearch:relation:entity` | grows | survivor filter on subject or object | grows with a hub, unless the mapping design indexes per member (§2.3) | `853e1e5b` + the above | stored value |
| `factSearch:relation:predicate+entity` | best effort | two filters | — | — | — |
| `memoryChoiceSearch:tag*` | bounded | the tag registry does not grow with documents | bounded | — | — |
| `memoryChoiceSearch:document*`, `entity*` | grows | deployment bound since #1648, but there is no index on the label order; the term uses `ILIKE` | bounded | `dbc2abc5`, `4332fb24` | index |
| `memoryChoiceSearch:predicate*` | grows | `GROUP BY predicate` over every visible relation | bounded only with an indexed set of predicates that have visible relations (§2.4) | `cf6e635e` | stored value or query shape |
| `selectedMemoryChoices:documents`, `claims` | bounded | these resolve the labels of filters saved on the documents tab (tags, read from the tag registry) and on the claims tab (a document, read from `documents_live`); a constant ID array reaches both by key (§2.1) | bounded | — | — |
| `selectedMemoryChoices:relations:*` | grows | constant fact IDs reach the fact arms, but each fact's evidence check builds the claim union (§2.2) | bounded | `aa12eb1e` | view shape |
| `itemDetail:document` (T4) | grows | `evidence_lineage` computes every fact's visibility (§2.2), plus survivor and view work | unverified hypothesis: grows with the document only if the endpoints' survivor checks and the evidence counts of hub facts linked from the document are bounded too (§2.2) | `aa12eb1e`, `0487689d`, `853e1e5b`, `2e7b8248` | view shape, config, stored values |
| `itemDetail:claim` | grows | a lookup by claim ID computes `document_versions_visible` whole (§2.1); its facts pay the claim union | expected bounded; to be verified on data in `0487689d` | `0487689d`, `aa12eb1e` | config, view shape |
| `itemDetail:entity` (T3) | grows | every part filters on a survivor; counts and documents are hub aggregates; the claims join computes `document_versions_visible` whole | grows with a hub's page order unless indexed per member (§2.3) | `853e1e5b`, `b1f733ee`, `0487689d`, `aa12eb1e` | stored values, config, view shape |
| `itemDetail:observation\|relation` | grows | in the Brain plans every fact's detail, even a small fact's, computes the claim union; a hub fact's evidence lists and counts also read all of its evidence | bounded only once the evidence lists are served in indexed pages and the counts are stored; stored counts alone leave the hub-sized lists | `aa12eb1e`, `2e7b8248`, `9d3534d6`, `4eb3ef75` | view shape, stored value, paging, index |
| `passageText:claim-chunk` | bounded | fetches one chunk body by key | bounded | — | — |

## 4. Operations and other HTTP reads

`combined_context` runs `claims_and_sources_context` and then the default
`facts_context`, so it inherits both.

| Read | Today | Why | Ticket |
|---|---|---|---|
| `resolve_entity` exact lemma (T0) | grows with the entities sharing a lemma | reads every alias with the lemma from the non-unique `ix_aliases_lemma_exact`, removes duplicates, then checks each candidate's liveness | `c930993e` |
| `resolve_entity` similar names (T1/T2, `surfaces/query_engine.py:6033`) | grows | every alias above the similarity threshold is collected, checked and sorted before `LIMIT 21` | `c930993e` |
| `resolve_entity` with `context_entity_ids` | grows | filters graph edges on survivor endpoints; pays the claim union | `853e1e5b`, `aa12eb1e` |
| `entities_current` liveness check (all operations) | grows with a merge cluster | walks the cluster's members and their provenance until a live one is found; a large cluster with stale provenance walks them all | `853e1e5b` |
| Anchored one-hop and guard (`spine/postgres_graph_sql.py:31`, `:175`), `graph_neighborhood` and `graph_path` per hop | grows | filter on survivor endpoints; the guard sorts all of the anchor's edges; each hop reads `entities_live` (§2.6) | `853e1e5b`, `10003149`, `c930993e` |
| `graph_citation_path` | grows with the head document's references | `crossrefs_live` groups and sorts all of a document's references before each hop's limit | `c930993e` |
| Entity-scoped testimony and fact nomination (`adapters/postgres_p1.py:1116`, `:1368`, `:1746`) | grows with a hub up to 50,000 rows, then refuses | counts the scope up to the budget, then enumerates and ranks it (§2.6) | `4f11e959` |
| Evidence for returned facts in `facts_context` (`_facts_context_evidence`, `query_engine.py:1543`, `:6424`) | grows | runs whenever facts are returned; it joins `v_memory_fact_claim_live` across the §2.2 union, so even one ordinary fact can pay deployment-wide claim work. A hub fact adds its evidence aggregate, and the per-stance limit comes after the count | `aa12eb1e`, `2e7b8248`, `c930993e` |
| Confirmation counts and `evidence_total` (`query_engine.py:6283`, `:6369`) | grows with a hub fact | per-fact evidence aggregates (§2.4) | `2e7b8248`, `c930993e` |
| Per-candidate confirmation | bounded per candidate, except the shared costs above | keyed per candidate; inherits the liveness walk, the claim union and evidence counts | as above |
| `support_state` in confirmation | grows | the `review_queue` probe scans | `4eb3ef75` |
| Contradiction co-members (`query_engine.py:6338`) | grows with a contradiction group | fully confirmed with no LIMIT, capped afterwards in Python | `c930993e` |
| Document filters (`core/document_filters.py`) | grows | `document_metadata` has no `doc_id`, date or language index; while any lineage is pending, unfiltered searches use this path too | `4f2fc99b` |
| Drained ANN cursor (`adapters/p1_ranked.py:464`) | grows on that path | `count(*)` of all searchable rows | `ef32fd87` |
| `_PENDING_IN_FORCE` (`query_engine.py:6905`) | grows with the unready backlog | `DISTINCT … ORDER BY` before `LIMIT` | `c930993e` |
| `GET`/`POST /search/{claims,chunks}` | grows on three paths; otherwise capped by the work budget, with a growing share of wasted candidates | budget-capped HNSW and BM25 with keyed confirmation; the served-version and time filters run per candidate; a drained vector cursor counts every searchable row; the POST document filters read `document_metadata` without an index; every call runs the pending probe (`_touched_pending`, `query_engine.py:774`), whose `DISTINCT … ORDER BY` grows with the unready backlog | `10c4c282`, `ef32fd87`, `4f2fc99b`, `c930993e` |
| `GET /lookup/relations`, `/lookup/observations` | grows (unanchored), or with a hub or an entity's history | no `ingested_at` index; anchored reads sort all of the entity's facts before the gate; the evidence gate aggregates; each returned fact's open-support flag scans the review queue (`_OPEN_SUPPORT_FLAGS`, `query_engine.py:7500`, no index on `candidate->>'fact_id'`) | `dbc2abc5`, `c930993e`, `08dc74e2`, `853e1e5b`, `4eb3ef75` |
| `GET /transcript/relation/{id}` | grows | an `OR` on the unindexed `related_relation_id` scans the adjudication log | `8de65b38` |
| `GET /hydrate/relation/{id}` | grows | the open-support flag of every returned relation scans the review queue (`_enrich_facts`, `query_engine.py:3098`; `_OPEN_SUPPORT_FLAGS`), even for a relation with one supporting claim; a hub fact also returns all supporting claims and documents unpaged | `4eb3ef75`, `9d3534d6` |
| `POST /documents/search` | grows | computed walk key, channels that group before their limit, `judged` union arms, an unbounded period scan | `ac8fa40a` |
| `GET /documents/{id}/sections/{key}/history` (*to verify*) | grows with a document or a hub section | loads every version and pages in Python | `9d3534d6` |
| `POST /documents/references`, incoming (and the default `both`) | grows with a hub document | index column order forces a sort of all incoming references | `9d3534d6` |
| `POST /documents/references`, outgoing | grows with one document | loads the source lineage's version history, then sorts the document's outgoing references in an order `ix_crossrefs_from` does not supply | `9d3534d6` |
| `GET /documents/{id}/versions/{vid}/references` | grows with the version's reference-generation history | repeated replacements add generations to the same unchanged version; the query sorts all of them before taking the newest 100, with no cursor (`spine/references.py:895`). It needs an index that supplies newest-first order, while still including active generations | `9d3534d6` |
| `POST /readiness` | grows with forget history | inspects the versions named in the request, but checks them against `forgets.version_ids` with an overlap no index serves (`spine/readiness.py:571`) | `9d3534d6` |
| `GET /forgets` | grows | unpaged (known, design §7.1) | `9d3534d6` |
| `GET /documents` | default bounded except under archive or version-deletion skew; a rare status grows | the order index supplies the default but includes archived documents, which the default hides. Lineages whose versions are all tombstoned are dropped by the inner `JOIN LATERAL` after the scan reaches them, and the latest-version lookup skips tombstoned versions (`spine/document_inventory.py:90`). The newest-version status is computed per row | `3a07bca8` |
| `GET /query/saved` | grows with the saved-query registry | returns every matching saved query without a page (`surfaces/query_sandbox/saved_queries.py:849`); the registry grows with saved queries, not with documents, up to its quota of 1,000 identities per deployment with 50 versions each (`saved_queries.py:52`) | `9d3534d6` |
| `GET /processing-layers`, `GET /operations`, `GET /deployment` | grows with archived processing gaps | all three use the same layer-state check, `_OPEN_GAP_EXISTS` (`spine/processing_layers.py:1434`). Its partial index includes the open gaps of archived documents, which are kept for unarchive, and the probe drops them only after the join, so an enabled layer with many archived gaps and no live one reads all of them | `212997aa` |
| `GET /identity/merges` | grows under reversal skew | `ix_merge_events_recent` orders every event; the page drops reversal rows with `NOT EXISTS` before filling (`spine/identity_surface.py:238`), so a run of reversals ahead of the first forward merge is read row by row | `212997aa` |
| Bounded: `/chunks/adjacent` (both forms), `/query/space*`, `GET /query/saved/{namespace}/{name}`, `GET /forgets/{id}`, `GET /tags` | bounded | keyed, a registry, or keyset over an index; running a saved query executes its own SQL, classified in §5 | — |

## 5. Documented examples

No shipped `examples.*` saved query is bounded in every case:

- `chunks_hybrid_rrf` grows before either channel searches: the bridge
  finds the embedding generation in force by sorting live chunks on
  `created_at` (`surfaces/query_sandbox/nomination.py:721`), an order no
  chunk index supplies (`c7ecf141`). Every `semantic_chunks` call pays the
  same. Its semantic call can also drain the vector cursor (`ef32fd87`).
- `claims_hybrid_rrf` has the same exhaustion path. Under the sandbox's
  current settings, it also grows when the cursor fills normally: both of
  its channels confirm nominations against `claims_live` with
  `claim_id = ANY(...)` (`surfaces/query_sandbox/nomination.py:325`), and the
  version join loses its key as in §2.1 (`0487689d`).
- `graph_citation_path` grows with the head document's references
  (`c930993e`).

The docs-site statements reviewed are the runnable statements in the SQL
blocks of `website/src/app/docs/reference/query-space/page.mdx` and
`guides/sql/page.mdx`. Some blocks there are function signatures, not
statements. One bounded example was found outside those pages: the keyed
`documents_live` lookup on `guides/cite-sources/page.mdx`.

Statements written inline on other pages were classified where they repeat
a cause below, but were not reviewed one by one, so their verdicts are
unverified:
- `reference/cli`, `reference/python-sdk`, `reference/http-api/query`;
- `guides/ask-about-the-past`, `guides/cite-sources`,
  `guides/bring-your-data`;
- `concepts/retrieval`.

The SQL on the self-hosting troubleshooting and observability pages is
operator SQL run against the database, not reads of the query surface. The
per-statement record is the D180 workload catalog (plan step 1), which
lists every runnable docs read.

The statements that grow do so for these reasons:

- §2.1 and §2.2: `claims_verbatim`, `chunk_neighbors`, `explain`,
  `facts_by_tag`, `multi_hop_context`, and the docs statements that join
  search results to current state;
- §2.3: `claims_about`, `documents_about`, `relation_current`,
  `observation_current`, `identity_as_of`, `entity_timeline`,
  `graph_neighborhood`, `graph_path`, and the docs graph examples;
- whole-deployment views: `changed_since`, `pages_about` (`10003149`);
- whole-view aggregates and shapes no index can serve:
  - `claims_as_of`;
  - the deployment-ID `count(*)`;
  - the `GROUP BY` counts by predicate and by `source_kind`;
  - `claim_text ILIKE`;
  - `versions_in_scope` without `doc_ids`;
  - the recursive `reach` example.

  These are tracked in `8dc6ef52` and `cf6e635e`.

The ask-about-the-past example is also incorrect (`c696af9d`).

## 6. Order of fixes

1. `0487689d` (sandbox join order) and `aa12eb1e` (union arms). Both change
   query shape and configuration only, not what any view means. They
   address §2.1 and §2.2, the two causes that appear in the most rows of
   §3 and §4. Each fix measures how much whole-view work it removes.
   Then the cheap index fixes that bound the default lists: `4eb3ef75` and
   `dbc2abc5`. (UMC #1648, for ticket `3af5383a`, already bound the
   documents list's default order, except under archive skew.)
   `deployment_id` is being dropped from the engine's data tables
   (Board `fd73567a`, release 0.23.0; one deployment per database, D68).
   Once it is gone, indexes lead with their real key, and UMC #1648's
   deployment bindings are removed with it. The fixes here add no
   `deployment_id` column or index key.
2. The stored values, each after a short design under D180 §5.2:
   - the survivor mapping (`853e1e5b`, owned by the #820 work), then the
     reads of one merge group that still scan the whole group (`cbfbdbf1`);
   - entity counts (`b1f733ee`, for T3 and the entity list);
   - fact evidence statistics (`2e7b8248`, for T2).
3. The rest, by user impact:
   - the hub refusal in the context operations (`4f11e959`);
   - document search (`ac8fa40a`);
   - substring search (`4332fb24`);
   - the predicate registry read (`cf6e635e`);
   - search version scope (`10c4c282`);
   - the remaining operation and route shapes;
   - the examples.

## 7. Not verified here

- The plans are estimates on a 40-document deployment, plus plan-shape tests
  on synthetic tables. Which index the planner chooses at 100,000 documents
  is confirmed in each fix with the growth harness.
- The operation and example rows, and the HTTP-route rows, come from code
  reading and from `EXPLAIN` on the empty migrated schema. Rows marked *to
  verify* were not re-checked. Each fix re-verifies its statement.
- Planning time under the default collapse limits was measured for the
  console statements only.

## Appendix: the two planner reproductions

Both ran on PostgreSQL 18.7 with `max_parallel_workers_per_gather = 0`.
They use temporary tables with synthetic integers.

**Forced join order (§2.1).**

```sql
CREATE TEMP TABLE a(id int PRIMARY KEY, d int);
CREATE TEMP TABLE b(d int PRIMARY KEY, x int);
CREATE TEMP TABLE b2(d int PRIMARY KEY);
INSERT INTO a SELECT g, g % 100000 FROM generate_series(1, 200000) g;
INSERT INTO b SELECT g, g FROM generate_series(0, 99999) g;
INSERT INTO b2 SELECT g FROM generate_series(0, 99999) g;
ANALYZE a; ANALYZE b; ANALYZE b2;
CREATE TEMP VIEW v AS
  SELECT a.id, b.x FROM a JOIN b ON b.d = a.d JOIN b2 ON b2.d = b.d;
SET join_collapse_limit = 1; SET from_collapse_limit = 1;   -- omit for the default
EXPLAIN ANALYZE
SELECT v.x FROM (VALUES (7), (9)) AS s(id) JOIN v ON v.id = s.id;
```

Results:

- **Default limits:** a nested loop with an index scan on each of `a`, `b`
  and `b2`, two rows each.
- **Sandbox limits:** hash joins over sequential scans of all three tables,
  200,000 joined rows, then a hash join to the two keys.
- **Sandbox limits with `enable_hashjoin`, `enable_mergejoin`,
  `enable_seqscan` and `enable_material` off:** a nested loop over all
  200,000 rows of `a` with a join filter on the key. No keyed path into the
  view was available.
- **`WHERE v.id = 7` under the sandbox limits:** index scans on all three
  tables.

**Join keys and UNION ALL arms (§2.2).**

```sql
CREATE TEMP TABLE a(id int PRIMARY KEY, d int);
CREATE TEMP TABLE b(d int PRIMARY KEY);
CREATE TEMP TABLE c(id int PRIMARY KEY, d int);
CREATE TEMP TABLE ev(fid int, id int, PRIMARY KEY (fid, id));
INSERT INTO a SELECT g, g % 1000 FROM generate_series(1, 200000) g;
INSERT INTO b SELECT g FROM generate_series(0, 999) g;
INSERT INTO c SELECT g + 300000, g % 1000 FROM generate_series(1, 200000) g;
INSERT INTO ev SELECT g % 50000, g FROM generate_series(1, 200000) g;
ANALYZE a; ANALYZE b; ANALYZE c; ANALYZE ev;
-- default collapse limits
EXPLAIN ANALYZE
SELECT ev.id FROM ev
JOIN (SELECT a.id, a.d FROM a JOIN b ON b.d = a.d
      UNION ALL SELECT c.id, c.d FROM c) AS u ON u.id = ev.id
WHERE ev.fid = 7;
```

Results:

- **Joined arm:** the `Append` returns 400,000 rows. The joined arm is a
  subquery scan computing all 200,000 rows of `a ⋈ b`, the plain arm scans
  all of `c`, and the hash join keeps 4 rows. With hash and merge joins
  disabled, the plan computes the same 400,000 rows.
- **Both arms plain tables:** an index-only scan on each arm's primary key,
  4 loops of 1 row.
- **Same union, joined arm kept, written as `CROSS JOIN LATERAL (… WHERE
  a.id = ev.id UNION ALL … WHERE c.id = ev.id)`:** index scans in each
  arm, 4 loops of 1 row.

