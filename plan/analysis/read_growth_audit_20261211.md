# Read growth audit: which supported reads grow with the deployment

*Analysis, 2026-12-11. Non-binding. It applies the rules of
[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment)
and the [read performance design](../designs/read_performance_design.md) to
every supported read pattern that existed on `main` at 6005be47d (v0.22.31).
The Board tickets named here, all tagged `read-performance` in project
`remember`, track the fixes; this note records why each pattern is or is not
bounded so that a reader can check the reasoning.*

## 1. What was audited and how

D180 rule 0 says a supported read whose work grows, by construction, with
the size of the whole deployment is a defect now. This audit asked that
question of every supported read pattern (design §7.1):

- the 88 SQL statements the remember.dev console can send
  (`web/src/lib/memory/memoryQueries.ts` and `memoryChoices.ts` in
  `writeitai/ultimate-memory-cloud`, enumerated by the Brain-checks suite A
  registry `web/prod-checks/consoleStatements.ts`, next pages included);
- the four assured operations: `resolve_entity`,
  `claims_and_sources_context`, `facts_context` and `combined_context`;
- the shipped `examples.*` saved queries and the SQL statements on the docs
  site.

The method was growth reasoning from the SQL and the schema, checked three
ways. Measurement here confirms the reasoning; it is not what decides a
defect (D180 §3).

1. **Plans on real data.** `EXPLAIN` (estimates only, no `ANALYZE`) of all 88
   console statements on the WriteIt Brain (40 documents) through the
   read-only Brain-checks key, one statement at a time. Plans hold no row
   data. On a deployment this small the planner prefers sequential scans,
   so the plans show *what* is computed (which relations are scanned without
   a key) rather than which index would be chosen at scale. Three count-only
   statements were also timed on the Brain.
2. **Plan-shape tests.** PostgreSQL 18.7 with every migration applied and no
   data: plans with hash and merge joins disabled show whether a keyed
   (parameterized) path exists at all, independent of statistics. Small
   temporary tables with 100,000–400,000 synthetic rows reproduced the two
   planner limits in §2.1 and §2.2 with `EXPLAIN ANALYZE`.
3. **Code reading** of the views' latest authored definitions
   (`spine/query_space/source_definitions.py` collects them), the real index
   catalog of the migrated schema, and the operation code paths.

The synthetic 10,000/100,000-document growth harness of D180 §8 did not exist
yet. Each fix measures before and after with it, or with the smallest local
synthetic setup that shows the growth.

## 2. The causes, in plain language

Most unbounded patterns trace back to a few causes. Each subsection explains
one with a small example.

### 2.1 The sandbox makes PostgreSQL join views in the written order

Every `/query/sql` statement runs with `join_collapse_limit = 1` and
`from_collapse_limit = 1` (`surfaces/query_sandbox/executor.py:1156`). These
settings were added in #211 because, at the time, PostgreSQL ran out of
resources while searching join orders over the deeply stacked graph-edge
views.

What the settings do: PostgreSQL normally treats a view as if its tables
were written into the outer query, so it can choose to look up a view's rows
by a key it already has. With both limits at 1, every view whose `FROM` has
more than one table is planned as a closed unit, and no outer key can be
passed into it. A one-row lookup that joins such a view therefore first
builds the whole view.

Example: `claims_live` is built from `claims`, `chunks`,
`document_versions_visible` (two tables) and `documents_live` (three
tables). Looking up one claim by its ID still builds every live document
and every visible version, because the key reaches only `claims`. In a
reproduction with a three-table view of 200,000 rows, joining two keys built
all 200,000 rows under the sandbox settings and used index lookups under the
defaults.

Restoring the default limits did not blow up planning time for the console's
statements: the slowest planned in 199 ms with the sandbox settings and in
203 ms with the defaults. Retrieval already dropped the same overrides for
the same reason
([retrieval work amplification](retrieval_work_amplification_20261106.md)).
Ticket `0487689d`.

### 2.2 A key cannot enter a UNION ALL arm that is itself a join

PostgreSQL passes a join key into the branches ("arms") of a `UNION ALL` only
when each arm is a plain one-table `SELECT`. A constant filter still reaches
every arm. This holds under the default settings too. Two private helpers
join on such unions:

- Every fact's visibility check (`v_memory_fact_source_qualified`) asks
  whether some evidence claim is visible, by joining evidence to
  `claims_visible_history UNION ALL v_memory_claim_carried_periodised`. Both
  arms are joins, so the statement builds **every visible and carried claim
  in the deployment** once, then matches. `v_memory_fact_claim_live`, behind
  `fact_claim_evidence_live` and `evidence_lineage`, has the same shape.
- The relation and observation arms of the fact view are joins too. So
  `evidence_lineage`, which joins the fact view by `(fact_kind, fact_id)`,
  computes the visibility of **every fact in the deployment** before it
  keeps the ones it needs.

On the Brain, the heaviest document's detail (T4) computes survivor walks
for all 1,981 entities, all 3,055 observations and all current claims to
list one document's facts. Checking visibility per evidence row instead, as
`fact_claim_evidence_live` does since #816, is not a way out: that variant
timed out at 5.1 s on the same document, against 1.4 s, because each
per-row check builds the claim union again. Ticket `aa12eb1e`.

### 2.3 Entity IDs in the views are computed per row, so filters on them cannot use an index

When two entities are merged, readers must see the surviving one.
`v_memory_entity_survivor` finds it for each row with a recursive walk along
the merge chain. Every entity column the views publish (`subject_entity_id`,
`object_entity_id`, `resolved_entity_id`, `entity_document_mentions.entity_id`
and others) is the output of that walk. An index can find stored values, not
computed ones. A filter such as "facts about entity X" therefore walks the
chain for every fact in the deployment and only then keeps X's. The Brain
plan for an entity's detail sorts 4,132 aliases, every alias in the
deployment, to show one entity's names.

The remedy is a stored survivor mapping (D180 §5), the work of draft #820
and design ticket `57e00b9c`. Ticket `853e1e5b` lists the read patterns it
must make keyed.

### 2.4 Sorting or showing values that aggregate across documents

Some values only exist after counting rows across the deployment:

- an entity's live mention and document counts;
- a fact's evidence counts and its newest evidence;
- the set of predicates in use.

No index can serve a sort on them, because they do not exist until counted.
The console's entity list counts every mention in the deployment on every
page, for every sort, to show counts. The observation list's "mentions" and
"last updated" sorts (T2) count all live evidence before showing 50 rows.

Counting for a single row is not bounded either when that row is a hub. An
entity mentioned in a quarter of all documents has a mention count that
grows with the deployment (D180 §4, rule 1.3). These values are stored at
write time under D180 §5.2:

- entity counts: ticket `b1f733ee`;
- fact evidence statistics: ticket `2e7b8248`.

The predicate vocabulary is small, so a bounded query shape suffices
(ticket `cf6e635e`).

### 2.5 Orders and filters with no usable index

These need an index or a query rewrite, not stored data:

| Pattern | Missing piece | Ticket |
|---|---|---|
| Lists ordered by `ingested_at` (facts, claims), entity name or `updated_at`, picker labels | an index on the sort key | `dbc2abc5` |
| `ILIKE '%term%'` on names, labels, titles | a trigram index on the searched column (existing ones cover `normalized_name`/`normalized_lemma`, which the console does not search) | `4332fb24` |
| `support_state`: an EXISTS on `review_queue` by `candidate->>'fact_id'` | any index with the fact key | `4eb3ef75` |
| `documentSearch` and the pickers bind no `deployment_id`, so no `(deployment_id, …)` index can supply their order | the equality in the console SQL | `3af5383a` |
| Document filters on latest-version status, archive state, file type, tags, version dates | stored or indexed filter values | `3a07bca8` |
| Operation document filters on `document_metadata` by `doc_id`, date, language | indexes | `4f2fc99b` |

### 2.6 Other causes

- **Partitions probed by key.** `chunks`, `mentions`,
  `resolution_decisions`, `chunk_claims` and two more tables are partitioned
  by month. Lookups by ID carry no month, so each lookup probes every
  partition. Work per lookup grows with the deployment's age (`0707a966`,
  research and design).
- **LIMIT applied last.** Some operation statements build and sort a set
  that grows with the deployment or with a hub, and cut it to k only at the
  end (`c930993e`).
- **Whole-deployment views.** `changes_visible` and `page_evidence_visible`
  begin with a `MATERIALIZED` CTE over the deployment (`10003149`).
- **Entity-scoped ranking over a hub.** Context operations scoped to
  entities enumerate the whole scope and refuse past 50,000 rows with
  `entity_scope_too_broad`. An unanchored `facts_context` scopes a second
  channel to its top 20 profile entities. One hub among them makes a plain
  question refuse (`4f11e959`).
- **ANN exhaustion proof.** A drained vector cursor counts the whole
  searchable table (`ef32fd87`).
- **Time-scoped claim browsing.** It builds the in-scope version set of
  every document (`74d8c51e`).
- **Documented examples** that count or group whole views (`8dc6ef52`).
  One example is also wrong: it filters `facts_as_of` output after the
  function's built-in `LIMIT 200` (`c696af9d`).

## 3. Console statements

"Bounded" means the work is proportional to the page or to one document
once the listed fixes land. Every row also pays §2.1 today whenever it joins
or nests a multi-table view; the table names `0487689d` only where that is
the main cost. Case names are the suite A registry's. A family row covers
its `:page2` variants.

| Case family | Verdict today | Why | Tickets | Fix rung |
|---|---|---|---|---|
| `seed:heaviest-document` | grows (registry-only probe, not a console pattern) | groups all live claims by document | — | — |
| `documentSearch:default`, `sort=oldest`, `sort=name`, `date=uploaded*` | grows | no `deployment_id` equality, so all documents are sorted after the latest-version LATERAL of each. Per-row summary subqueries rebuild `documents_live` (§2.1) | `3af5383a`, `0487689d` | query shape (UMC), config |
| `documentSearch:term=*` | grows | no trigram index on title or URI; a no-match term walks everything | `4332fb24`, `3af5383a` | index, query shape |
| `documentSearch:status=*`, `date=published*`, `date=modified*`, `type=markdown`, `tags=*` | grows for rare matches | filters on derived or unindexed values while walking the upload order | `3a07bca8`, `3af5383a` | index, stored value |
| `claimBrowse:time=current` | grows | no claim `ingested_at` index; `documents_live` join built whole | `dbc2abc5`, `0487689d` | index, config |
| `claimBrowse:time=at\|overlap\|history` | grows | `versions_in_scope` without `doc_ids` builds every document's scope set | `74d8c51e`, `dbc2abc5` | query shape, index |
| `claimBrowse:time=*+document` | bounded by the document after `0487689d` | keyed by `doc_id` | `0487689d` | config |
| `entitySearch:sort=name\|updated` | grows | the counts CTE covers the whole deployment on every page; no name or `updated_at` index | `b1f733ee`, `dbc2abc5` | stored value, index |
| `entitySearch:sort=mentions` | grows | sort on a mention aggregate | `b1f733ee` | stored value |
| `entitySearch:term=*` | grows | no trigram index on `canonical_name`/`alias_text`; alias branch filters on a survivor | `4332fb24`, `853e1e5b`, `b1f733ee` | index, stored value |
| `factSearch:observation:sort=recorded` | grows (1.1–1.7 s on 40 documents) | no `ingested_at` index; claim union per statement; `support_state` scan | `dbc2abc5`, `aa12eb1e`, `4eb3ef75` | index, view shape |
| `factSearch:observation:sort=mentions\|updated` (T2) | grows (timeout) | sort on an evidence aggregate over the deployment | `2e7b8248` + the above | stored value |
| `factSearch:*:term=*` | grows | no trigram index on statement, label or predicate; subject and object name match filters on survivors | `4332fb24`, `853e1e5b` + the above | index, stored value |
| `factSearch:relation:time=*` | grows | as `sort=recorded` | `dbc2abc5`, `aa12eb1e`, `4eb3ef75` | index, view shape |
| `factSearch:relation:predicate` | grows | a hub predicate's relations sorted without `(predicate, ingested_at)` | `dbc2abc5`, `aa12eb1e` | index |
| `factSearch:relation:entity`, `predicate+entity` | grows | survivor filter on subject or object | `853e1e5b` + the above | stored value |
| `memoryChoiceSearch:tag*` | bounded | the tag registry does not grow with documents | — | — |
| `memoryChoiceSearch:document*`, `entity*` | grows | no label order index, no `deployment_id`, `ILIKE` | `dbc2abc5`, `3af5383a`, `4332fb24` | index, query shape |
| `memoryChoiceSearch:predicate*` | grows | `GROUP BY predicate` over every visible relation | `cf6e635e` | query shape |
| `selectedMemoryChoices:documents`, `claims` | bounded | keyed by IDs | — | — |
| `selectedMemoryChoices:relations:*` | bounded after `aa12eb1e` | keyed by fact ID; today each fact builds the claim union | `aa12eb1e` | view shape |
| `itemDetail:document` (T4) | grows | `evidence_lineage` computes every fact's visibility (§2.2); nested views built whole | `aa12eb1e`, `0487689d` | view shape, config |
| `itemDetail:claim` | bounded after `0487689d`, `aa12eb1e` | keyed by claim; joins rebuild views; claim facts pay the union | `0487689d`, `aa12eb1e` | config, view shape |
| `itemDetail:entity` (T3) | grows | every part filters on a survivor; counts and documents are hub aggregates; the claims join rebuilds `claims_live` | `853e1e5b`, `b1f733ee`, `0487689d`, `aa12eb1e` | stored values, config, view shape |
| `itemDetail:observation\|relation` | grows for hub facts | keyed fact, but its evidence lists and counts read all of a hub fact's evidence; claim union per check | `2e7b8248`, `aa12eb1e`, `4eb3ef75` | stored value, index, view shape |
| `passageText:claim-chunk` | bounded | keyed chunk body fetch | — | — |

## 4. Assured operations

`combined_context` runs `claims_and_sources_context` and then the default
`facts_context`, so it inherits both.

| Statement or fragment | Verdict | Why | Ticket |
|---|---|---|---|
| Anchored one-hop and guard (`spine/postgres_graph_sql.py:175`, `:31`), `graph_neighborhood` per hop | grows | filter on survivor endpoints; the guard sorts all of the anchor's edges | `853e1e5b` |
| `resolve_entity` T1/T2 blocks (`surfaces/query_engine.py:6033`) | grows | every alias above the similarity threshold is materialized, walked and sorted before `LIMIT 21` | `c930993e` |
| `resolve_entity` T0 exact lemma | bounded | `ix_aliases_lemma_exact` | — |
| `entities_current` liveness EXISTS (all operations) | bounded per row; a hub with stale provenance can walk all of its decisions | stops at the first live row | (stored liveness, not filed) |
| Entity-scoped testimony and fact nomination (`adapters/postgres_p1.py:1116`, `:1368`, `:1746`) | grows with a hub, then refuses at 50,000 | enumerates the whole scope, then ranks | `4f11e959` |
| Confirmation counts and `evidence_total` (`query_engine.py:6283`, `:6369`) | grows with a hub fact | per-fact evidence aggregates | `2e7b8248`, `c930993e` |
| `support_state` in confirmation | grows | `review_queue` scan | `4eb3ef75` |
| Contradiction co-members (`query_engine.py:6338`) | grows with a group | fully confirmed, capped in Python | `c930993e` |
| Document filters (`core/document_filters.py`) | grows | `document_metadata` has no `doc_id`/date/language index | `4f2fc99b` |
| Drained ANN cursor (`adapters/p1_ranked.py:464`) | grows on that path | `count(*)` of all searchable rows | `ef32fd87` |
| `_PENDING_IN_FORCE` (`query_engine.py:6905`) | grows with the unready backlog | `DISTINCT … ORDER BY` before `LIMIT` | `c930993e` |
| Keyed chunk, mention and decision lookups (all) | grows with deployment age | monthly partitions probed by ID | `0707a966` |
| Nomination confirm per candidate; selected occurrences; effective intervals; small fixed lookups | bounded | keyed per candidate | — |

## 5. Documented examples

Of the 19 shipped `examples.*` saved queries, 3 are bounded
(`claims_hybrid_rrf`, `chunks_hybrid_rrf`, and probably
`graph_citation_path`). Of about 23 statements on the docs site, one is (a
keyed `documents_live` lookup). The others grow for these reasons:

- §2.1 and §2.2: `claims_verbatim`, `chunk_neighbors`, `explain`,
  `facts_by_tag`, `multi_hop_context`, and the docs statements joining search
  results to current state;
- §2.3: `claims_about`, `documents_about`, `relation_current`,
  `observation_current`, `identity_as_of`, `entity_timeline`,
  `graph_neighborhood`, `graph_path`, and the docs graph examples;
- whole views: `changed_since`, `pages_about` (`10003149`);
- whole-view aggregates and unindexable shapes: `claims_as_of`, the
  deployment-ID `count(*)`, the `GROUP BY` predicate and `source_kind`
  counts, `claim_text ILIKE`, `versions_in_scope` without `doc_ids`, and the
  recursive `reach` example (`8dc6ef52`, `cf6e635e`).

The ask-about-the-past example is also incorrect (`c696af9d`).

## 6. Order of fixes

1. `0487689d` (sandbox join order) and `aa12eb1e` (union arms). Both are
   engine query-shape changes with no semantic change, and together they
   remove most whole-view builds: T4 becomes bounded by the document, and
   every fact read stops building the claim union. Then `4eb3ef75`,
   `dbc2abc5` and `3af5383a`, the cheap index and console fixes that bound
   the default lists.
2. The stored values, each after a short design under D180 §5.2:
   - the survivor mapping (`853e1e5b`, owned by the #820 work);
   - entity counts (`b1f733ee`, for T3 and the entity list);
   - fact evidence statistics (`2e7b8248`, for T2).
3. The rest by user impact: the hub refusal in the context operations
   (`4f11e959`), search (`4332fb24`), the predicate vocabulary (`cf6e635e`),
   time-scoped claims, operations shapes, examples, partitions.

## 7. Not verified here

- Plans were estimates on a 40-document deployment plus plan-shape tests on
  an empty schema. Which index the planner picks at 100,000 documents is
  confirmed per fix with the growth harness.
- The operation and example rows marked "subagent audit" in their tickets
  were read from code and `EXPLAIN` on the empty schema. Each fix
  re-verifies its statement.
- Planning time with default collapse limits was measured for the console
  statements only. The examples, docs SQL and Cypher-compiled statements
  are checked in `0487689d`.
