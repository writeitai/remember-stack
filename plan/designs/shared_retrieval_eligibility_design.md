# Shared retrieval eligibility and candidate-driven provenance

Status: accepted design (D153); implementation/qualification status and exact
evidence are recorded in [the delivery plan](../plans/shared_retrieval_eligibility.md). Claude Opus 5.5 HIGH approved the contract at
`431900b1d` with zero remaining blockers; [review and execution identity](../analysis/retrieval_eligibility_reviews_20261112/opus-r3-review.md).
The owner authorized implementation after this review. The ordered bridge
amendment was approved at `68e156154` ([Opus review](https://github.com/writeitai/remember-stack/pull/587#issuecomment-6830637190));
its [analysis and rejected UUID-order plans](../analysis/ordered_document_bridge_20261112.md)
record why the existing document index must change. This amends D142/D149's
physical execution and D23's unsupported UUID-derived pruning assumption;
eligibility, ranking, finite budgets and D56 reuse semantics remain intact.

> **[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) amendment (2026-12-11).** This design describes D153's shipped
> execution. Where it forbids persistent visibility state (§3, §8), keeps
> counts as demand-prunable read-time aggregates (§4.1, §4.3) or resolves
> endpoints by a per-row recursive walk (§4.3), D180 now governs: a value
> whose read-time computation would make a supported read grow with the
> deployment is stored at write time under [read performance §5.2](read_performance_design.md#52-the-maintenance-contract), and those clauses say so in
> place. [D181](entity_survivor_mapping_design.md) stores the survivor that
> §4.3's endpoint lookups read. Shared eligibility, the provenance order, endpoint semantics, the
> accepted partition-probe overhead (which grows with a deployment's age, not
> its size), the ban on guessed time bounds and every correctness boundary
> stay binding.

> **D163 amendment (2026-11-27).** §§4.3, 6.1 and 9.1 specify
> evidence-first fact eligibility and stored-endpoint survivor lookups.
> [D163](../../decisions.md#d163-drive-fact-eligibility-from-its-own-evidence) ·
> [Hosted evidence](../analysis/evidence_driven_fact_eligibility_20261127.md)

## 1. Problem, evidence and intended result

Retrieval must return evidence that satisfies its source, identity and time
rules. Today some SQL recalculates the same entity's source visibility for
every candidate. Even a single visibility lookup can expand into excessive
source-coordinate work. A finite search deadline consequently returns an
incomplete answer on a small, otherwise healthy store.

The [analysis and measured plans](../analysis/retrieval_filtering_reliability_20261112.md)
reproduce this on two retained LoCoMo stores with no model calls. Native
16-claim hydration takes 15.35 seconds and executes entity visibility 16 times;
a SQL-only shared-coverage prototype returns identical complete values in
1.02 seconds. It loads 256 claims in 1.16/1.17 seconds on the two stores.
Scoped fact nomination and a 36-ID unscoped fact confirmation batch also
exceed 20 seconds. Their failures are not evidence of an infinite refill loop.

The change removes repeated eligibility work and keeps selective predicates
attached to their candidate IDs in the actual PostgreSQL execution plan.
It preserves what qualifies, what ranks, what is counted and what an early
stop means. It must work for arbitrary projects and data sizes; no question,
person, conversation, keyword, gold answer or benchmark exception enters SQL.

## 2. Scope and invariants

This design covers current-identity entity visibility, scoped claim/chunk
coverage, fact nomination/confirmation/hydration that uses the existing
visible-fact authority, and their shared SQL definitions. The engine remains
a single-deployment memory library. No cloud-owned truth or provider reranker
is introduced.

Every read retains:

- deployment ownership and the active model/policy generation;
- deletion, live-lineage, version, ready-reading and coordinate eligibility;
- survivor/merge identity, active status and the latest unsuperseded resolution
  decision ordered by decision timestamp and ID;
- D140 selected-version/occurrence and fact-evidence gates;
- world-time and belief-time predicates, unknown/open date distinctions,
  superseded facts and the current-versus-reconstructed identity regime;
- D54 support/contradiction counts and zero-support behavior;
- distinct requested-entity coverage, deterministic score/ID ordering,
  nomination limits, hydration drops and explicit truncation/negative results.

An entity may remain visible through an older version of a live lineage even
when its current mention count is zero. The document-entity bridge remains an
independent source of visibility. Claims do not acquire semantic supersession.
Neither a stored vector nor an active flag proves complete source eligibility.

An existing unsupported query combination keeps its current explicit error;
optimization must not silently implement it using a different time regime.

## 3. Read lifetime and sharing boundary

One operation retains D142's admitted read-only repeatable-read snapshot,
deadline and pinned evaluation instant. Nested reads join it. An eligibility
result is reusable only inside that operation and under exactly the same
deployment, entity/identity regime and time parameters.

Use SQL materialization for **distinct bounded input IDs and shared membership
results**, not complete project exports. SQL statement batches remain bounded
by the existing hydration size. Within each statement a distinct endpoint's
visibility is evaluated once and reused across all matching candidates. A
statement that follows may repeat that bounded calculation: this design does
not promise a persistent temporary table or exactly one lookup across every
statement in a multi-batch operation. The underlying lookup must therefore
also be candidate-driven.

D153 adds no process-wide cache, TTL, cross-request memoization, temporary
write table or new persistent visibility projection, and none of those is
allowed as an unmaintained cache. A persistent stored value maintained under
[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment)'s contract is not such a cache; it is the expected remedy where
read-time computation would grow with the deployment. No cached proof is
passed into an unrelated standalone operation. Shared source eligibility is
a SQL relation of IDs, not an untyped application-side boolean that lets a
caller skip checks.

## 4. One maintained source of eligibility

### 4.1 Entity provenance: constrain the existing probe chain

The D149 definition takes the reverse merge members of each candidate (walked
at read time before [D181](entity_survivor_mapping_design.md#72-reverse-member-lookups),
read from the stored survivor mapping since), starts from unsuperseded
decisions for those members, and checks the latest decision per mention. These semantics are retained. The defect is physical: the captured
`conv26/scoped-claims_and_sources_context/plan-004.json.gz` joins 3,701 decisions
to 19 versions (70,301 pairs), probes chunk partitions by document for every
pair, and joins the mention's own chunk last. Its document-bridge alternative
also builds a hashed set from every live document. The corrected probe must
pass the actual-plan gates; an equality predicate alone is not proof of
bounded work. The failed document-bridge hypothesis returned to design review
and produced the ordered replacement below.

For one terminal entity, retain reverse merge enumeration but enforce the
following correlated chain. (The reverse enumeration and the per-member
probe chain below are the shipped execution and define the authority check's
semantics. Under [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) the check is keyed by the deployment and its work for
one candidate stays bounded however large the merge cluster is, including a
large cluster with no surviving source; enumerating the members or probing
each one on every read is a growth defect. A stored per-survivor provenance
value, maintained under D180's contract with exactly these D48 semantics, is
the expected remedy.) Each stage projects only the coordinates needed
by the next, and uses a lookup boundary where needed to prevent reordering:

| Probe | Key and existing access path |
| --- | --- |
| Terminal and reverse members | `v_memory_entity_survivor` by survivor: one range of the stored mapping's terminal index, which holds the terminal and its members ([D181](../../decisions.md#d181-entity-survivors-are-stored-at-write-time)) |
| Member's candidate decisions | `ix_resdec_entity_live (deployment_id, entity_id, mention_id) WHERE superseded_by IS NULL` |
| Latest decision for that mention | `ix_resdec_live (mention_id) WHERE superseded_by IS NULL`, ordered among **all** matching decisions by `decided_at DESC, decision_id DESC`; not restricted to the candidate member |
| Decision's mention | Partition primary-key prefix `mention_id`; check deployment |
| Mention's chunk | Partition primary-key prefix `chunk_id`; check the mention's deployment and `doc_id` before other joins |
| Chunk's version | `document_versions` primary key `version_id`, through the existing visible-version relation with deployment/document checks |
| Recorded reading | `document_representations` primary key `representation_id`, checked against the chunk's version/deployment and `status=ready` |
| Independent document bridge | Per-member/deployment probe through the ordered `ix_documents_entity` definition below, with the nondeleted-document predicate; no all-document hashed or competing deployment-wide ordered scan |

The mention/chunk lookups must precede the broader version/reading joins.
An entity qualifies through **any ready reading of any nondeleted version of
its live lineage**, including a replaced reading that remains ready. Do not
substitute `chunks_live`, `chunks_all_versions_live`, current content or the
version's current reading for this entity-provenance rule. The latest decision
is chosen across all unsuperseded decisions of the mention, including a later
decision that moved it to a non-member. A document bridge still qualifies
independently without inventing a ready-version requirement for that bridge.

Current mention/document counts remain separate from visibility. D153 kept
them as demand-prunable current-content aggregates; under [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment), a count a
supported read sorts or filters on, or shows on a row whose input grows with
the deployment, is stored at write time. Visibility with zero current counts
remains valid. Missing,
inactive, merged-away and provenance-free requested entities remain absent;
merge cycles/dangling redirects and deployment boundaries keep their existing
meaning, without an invented recursion-depth cap.

#### Ordered document bridge and its online index replacement

A missing bridge must not scan unrelated documents. Under skew, an equality
predicate with `OFFSET 0` can still choose a sequential scan. An ordinary
UUID `ORDER BY doc_id LIMIT 1` can instead choose the existing deployment/UUID
unique index, scanning unrelated member IDs while expecting an early match.
Measured million-document fixtures demonstrated both failures. Widen the
existing `ix_documents_entity`, retaining one serving index, to:

```sql
CREATE INDEX ix_documents_entity ON public.documents
  (document_entity_id, deployment_id,
   ((doc_id::text) COLLATE pg_catalog."C"))
  WHERE document_entity_id IS NOT NULL;
```

The correlated membership probe keeps all three predicates (deployment,
member and `deleted_at IS NULL`) and uses `ORDER BY document.doc_id::text
COLLATE pg_catalog."C" LIMIT 1 OFFSET 0`. This order selects any live bridge;
it is not relevance, temporal or identity order. Only this native expression
index supplies it without sorting. `OFFSET 0` prevents PostgreSQL from
simplifying EXISTS and discarding the ordering. Fixed C collation gives byte
order independent of the database default or external ICU/glibc collation
versions. A UUID's canonical text is always bounded to 36 characters. No
user value, public row, scoring input or reuse key changes.

Tombstoned documents remain indexed: entity FK cleanup must find them too.
Do not add `deleted_at IS NULL` to the index predicate. A member with only
tombstoned bridges may scan its own history; qualify that cost separately
from unrelated-row amplification and retain the operation deadline. The
current source does not actively assign this compatibility bridge (D134 §7),
but historical/custom stores may populate it. Qualification must include
populated data, multiple deployments, absent/common/distinct keys and generic
prepared plans, using only the final serving index. This is actual-work
qualification of the supported planner, not a promise about future planners
or operator-added competing expression indexes.

The unreleased index revision builds only `ix_documents_entity_d153` as the
replacement, concurrently under the native session migration lock. Shape A is
the exact original one-UUID-key index; shape B is the definition above. Both
are public.documents ordinary nonunique/nonexclusion B-trees, with precisely
the stated key order, predicate and no INCLUDE columns. Require pg_catalog
UUID opclasses on UUID keys, pg_catalog text_ops on the expression, zero order
options, no expression in A and exactly UUID-to-text in B. Only B's third key
has pg_catalog C collation. A usable index has indisvalid, indisready and
indislive true. Any differently shaped/bound object at either fixed name
fails setup without being removed.

| Serving name | Staging name | Native action |
| --- | --- | --- |
| Valid source | absent | Build exact destination concurrently |
| Valid source | invalid exact destination | Drop/rebuild only own invalid staging index |
| Valid source | valid destination | Drop source concurrently, rename staging |
| Invalid/not-ready source | valid destination | Finish interrupted concurrent drop, rename staging |
| Invalid/not-ready source | absent or invalid | Fail; no validated replacement |
| absent | valid destination | Finish rename after committed drop |
| absent | absent or invalid | Fail; no validated replacement |
| Valid destination | absent | Completed replacement; continue revision stamp |
| Destination invalid or unexpected staging beside destination | any | Fail for inspection |
| Foreign/mismatched object | any | Fail without adopting/removing it |

Recheck the exact ready replacement before drop and rename. Upgrade uses A→B;
native downgrade uses B→A with the same fixed staging name, restoring the old
physical schema. A cancelled concurrent drop may leave the source invalid or
not ready; a cancelled create leaves the own staging index invalid. These are
native DDL completion states, not a journal or release recovery framework.
Each revision commits before the subsequent ordinary view revision can wait
on readers. Reject leftover staging objects and a wrong serving shape in the
current catalog contract. Previously built unmerged prototype stores are
recreated from protected originals when unreleased migration text changes;
never stamp edited SQL over them.

The index increases storage and write/build I/O. In a highly duplicated
million-document fixture its measured size is 95,600,640 bytes versus
6,504,448 bytes for the old index; ordinary distinct-key costs must also be
recorded. Both coexist temporarily during replacement, adding peak disk/WAL.
Measure rather than claiming a universal per-document cost or free capacity;
D152 native allocation capture includes the actual resulting forks.

#### Partition cost is explicit, not claimed away

Mention/chunk UUID probes lack the partition timestamp. Their primary keys
include `created_at`; decisions are partitioned on `decided_at`. These lookups
can visit each retained partition. This design intentionally **accepts linear
partition-probe overhead** and does not introduce a new global UUID locator,
writer-maintained routing state or partition/reuse-key migration to eliminate
it. It must not be described as constant work independent of partition count.
D23 §12's UUIDv7-derived time-bound pruning is not implemented: current writers
mint opaque `uuid4` values. This design does not rely on that promised routing
mechanism and amends the binding schema design accordingly. Never add a guessed
or correlated timestamp bound to an opaque-ID authority lookup: it can silently
exclude valid evidence. There is no ID-minting or timestamp-column change.

The forbidden amplification is scanning unrelated rows inside those partitions
or multiplying candidate decisions by unrelated versions/documents/chunks.
Measure and report planning time and per-partition point probes as partitions
grow. Existing finite operation deadlines remain the reliability boundary;
excessive partition fanout is an explicit measured limitation, not an empty
successful search or a reason to relax visibility. This is a deliberate scope
choice for this fix and must be accepted in review.

### 4.2 Claims and chunks: calculate coverage as a set

Use one shared typed SQL builder for claim-ID and chunk-ID coverage. Its
variable coordinate is an internal allowlisted choice, not user-provided SQL.
For a statement's candidate IDs and requested entity IDs:

1. Materialize the distinct requested entities that pass the authoritative
   current-entity visibility relation for the operation's deployment.
2. Read `v_memory_mention_current_content`, restricted to that deployment and
   candidate claim/chunk IDs, and join its survivor IDs to the visible set.
3. Group by candidate ID and count distinct requested survivor entity IDs.
4. Join positive coverage to the existing claim/chunk hydration query. Keep
   its existing testimony, source-coordinate, selected-version and occurrence
   predicates before any result cut.

This factors the existing `mentions_live` semantics: it is current-content
mentions left-joined to visible survivor entities; an explicit resolved-entity
filter turns the nullable join into the corresponding positive membership.
Unresolved mentions and mentions of another entity still do not give coverage.
Duplicated mentions, redirect members and repeated requested IDs do not inflate
coverage. The claims and chunks paths share this definition, including D140's
scoped statement builder. Explicit claim `entity_id` equality filters use the
same visible-entity/mention contract; equality predicates stay conjunctive,
and only requested ranking anchors contribute to coverage. Unscoped queries
without an entity filter do not pay for this CTE.

The existing current-content projection remains the source-coordinate
authority. Do not copy its deleted-source/reading predicates into a second
approximate query. Historical-identity reconstruction continues to use its
own existing authority; a current-entity CTE cannot substitute for it.

#### Entity-driven mode: nomination and its budget use the same relation

Coverage hydration begins from candidate claim/chunk IDs. Scoped search and
nomination also need the inverse direction: begin from requested entities,
without evaluating every current mention in the deployment. Its relation is:

1. Requested visible survivor IDs under the operation's current-identity scope.
2. Their reverse merge members: the rows of `v_memory_entity_survivor` whose
   survivor is a requested ID, read from the stored mapping
   ([D181](entity_survivor_mapping_design.md#72-reverse-member-lookups)).
3. Candidate decisions through `ix_resdec_entity_live`.
4. Latest unsuperseded decision across **all** decisions of each mention through
   `ix_resdec_live`, including decisions moved to another entity.
5. The decision's own mention by its partition primary-key prefix.
6. That mention's current-content coordinate via a correlated, mention-ID-bound
   lookup of the existing canonical current-content projection: correct chunk,
   document/version and current ready reading, with its nullable visible-claim
   gate preserved. This is distinct from §4.1's any-ready-reading entity gate.
7. Group by the claim or chunk coordinate and count distinct requested survivors.

`_run_testimony`, `nominate_testimony_scored`, `_entity_tiers` and the scope
budget helper must consume this same entity-driven relation. The budget counts
its qualifying mention rows, before grouping, not a different approximation.
A `LIMIT budget+1` on a deployment-wide `mentions_live` filter is insufficient.
The inverse relation must equal that public filter in the independent oracle.

D140's **pending-lineage counterfactual probe** is a different content regime,
not answer eligibility. When its explicit `pending_doc_ids` input is present,
it must still discover an entity mentioned only in an older readable edition
while the edition now in force is converting. Reuse the same requested-survivor,
reverse-member, latest-decision and own-mention probes, but bind that mention's
chunk through `chunks_all_versions_live` (the version's current ready reading).
Keep the existing pending-lineage/time predicates and mention-row budget in
that same statement. This can report pending freshness metadata; it never makes
the older text eligible as a current answer. Ordinary nomination and hydration
retain current-content coverage. The existing D140 three-edition pending test
is a required regression gate.

Filtering early decisions/current coordinates may still examine substantial
**requested-entity provenance**, including invisible early decisions. The row
budget is not a bound on every physical access; the existing deadline remains
explicit. Unrelated current mentions must not multiply work. Claim-ID hydration
still excludes nullable claim coordinates; chunk coverage retains a qualifying
mention even if its claim coordinate is null, matching today's semantics.

#### Access paths and the missing chunk index

Claim coverage starts through `ix_mentions_claim (claim_id)`, filtered by
deployment. Chunk coverage gets a new parent B-tree
`ix_mentions_deployment_chunk (deployment_id, chunk_id)` with matching leaf
indexes, so a selected chunk does not scan all mentions of a long document.
Both still incur the explicit partition fanout above. Reading the existing
current-content projection must retain its nullable claim-ID gate: a mention
whose claim is not visible contributes no claim coverage.

Build the new nonunique index without a corpus-wide write outage: create a
parent index on `ONLY mentions`, build matching indexes concurrently on its
leaves/default partition, then attach them and verify parent/leaf validity.
New partitions inherit the parent index. The native Alembic runner acquires
a database-scoped **session** advisory migration lock before reading revision
state and holds it across autocommit index-build phases. Ordinary reads and
ingestion do not take that lock.

Concurrent builds run outside transaction blocks; final view/manifest-related
DDL and the revision update run normally after index qualification. The native
runner commits each revision separately, releasing index-attachment metadata
locks before the following view revision can wait for readers. The runner
uses short lock waits and retries a contended revision with bounded backoff.
[The migration contract](packaging_distribution_design.md#61-migration-compatibility)
specifies the policy. Under the native migration lock, an interrupted
own-named invalid leaf index is
dropped concurrently and rebuilt; an existing valid index is reused only if
its table/key/definition matches exactly. A foreign or mismatched object fails
setup. Re-enumerate partitions before completing attachment and serialize
the final metadata step with native DDL locking. PostgreSQL marks the parent
valid when every partition has a matching attached index; verify this via
`pg_index.indisvalid` and the complete leaf inventory, rather than setting a
flag ourselves. Refuse offline `--sql` mode for this revision because its
catalog-driven concurrent leaf work cannot be emitted as a truthful offline
upgrade. Do not start
serving a new schema revision while this migration remains incomplete. This
is forward completion of one index build, not a release recovery framework.

The new index adds one B-tree entry per mention, build I/O/WAL and ongoing
write/storage cost. Record index bytes, WAL/build duration and peak resources;
no zero-cost or customer-margin claim is made. Build/index lock qualification
is required on populated data. The PostgreSQL procedure is supported by
[CREATE INDEX](https://www.postgresql.org/docs/18/sql-createindex.html), retrieved
2026-11-14; online parent creation itself is not supported, hence leaf builds.

### 4.3 Facts: one source-qualified projection, one endpoint rule

The private view `public.v_memory_fact_source_qualified` provides the
source and presentation rows in this column order.

```text
deployment_id, fact_kind, fact_id, subject_entity_id, predicate,
object_entity_id, statement, fact_label, valid_from, valid_until,
ingested_at, invalidated_at, contradiction_group, confidence,
evidence_count_current, contradict_count_current, support_state_current,
valid_precision
```

Its per-kind `UNION ALL` arms expose the stored relation and observation
fields with resolved survivor IDs. Source membership requires raw evidence
of either stance whose deployment, claim and document match a historical or
carried claim. The D54 lineage counts through
`v_memory_evidence_lineage_live` and the D159 archive-aware support state
keep the deployed `p9_55_0076` definition as their meaning; D153 computes
them at read time, and under [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) a view may instead read them as stored
values maintained and parity-tested against that definition. Source
membership is independent of the displayed counts and support state.

`v_memory_fact_visible` also requires the subject survivor to match
`entities_current` by deployment and ID. A relation requires the same for
its object. `memory_v1.facts_visible_history` projects the eighteen columns
above explicitly. Preserve existing output types and column sets, including
for whole-row and `*` consumers.

Under D163, `fact_eligibility_ctes` uses the keyed probes below for both
candidate IDs and confirmed fact rows. Broad claim, fact and evidence SQL
keeps set-based source joins. Share visibility and presentation predicates
across the two forms, including the D54 and D159 expressions. Keep migration
definitions immutable and verify the runtime endpoint rule against the public wrapper.

For a native statement, deduplicate `(fact_kind, fact_id)` for shared
eligibility work. Materialize source-qualified **candidate IDs and required
endpoint/ranking/time fields only** through per-ID constrained lookups.
Materialize distinct subject/object survivor IDs. Drive correlated
`entities_current` point lookups from that endpoint set, with a lookup
boundary, and materialize their membership results. A plain unbounded `IN` join that
reorders into a deployment-wide entity export is insufficient. Join the
visible endpoint set to all candidate facts. A relation whose endpoints are
equal has one lookup but retains distinct-entity coverage; either missing
endpoint excludes it. Hydration obtains presentation/count fields only for
eligible candidates. No `SELECT *` forces counts into nomination materialization.

#### Candidate-bound source membership and survivor resolution

For each kind, test source membership with `EXISTS`. Select the fact's
raw evidence with deployment and fact ID inside a correlated
`LATERAL (... OFFSET 0)` lookup. Check those rows against the historical and
carried membership arms, binding deployment, claim ID and document inside
each arm. Each fact yields at most one source row, regardless of how many
evidence links qualify. The lateral lookup receives keys from the previous
row, and `OFFSET 0` keeps PostgreSQL from flattening it into a join that can
start with unrelated evidence.

In the private `v_memory_claim_history_by_id` lookup, use the claim's
deployment, document and origin chunk ID inside a fenced chunk lookup.
Check the live document and fence the visible-version and ready-representation
probes by the chunk's full coordinates. Preserve ready origins in superseded
versions or replaced readings. The carried arm uses the same keyed origin
check inside `NOT EXISTS (... OFFSET 0)`. It requires current testimony in
a periodised live document and an occurrence in a non-deleted version's current
ready reading. Bind the occurrence by deployment and claim ID, then its chunk
by deployment and chunk ID with a matching document inside the probe.
[Deployed history](../../src/rememberstack/spine/migrations/versions/p9_04_0025_coordinate_binding.py#L258) ·
[Deployed carried membership](../../src/rememberstack/spine/migrations/versions/p9_48_0069_shared_eligibility.py#L174)

Resolve each stored endpoint in its own `LATERAL (... OFFSET 0)` lookup
of `v_memory_entity_survivor`. The fact's deployment and stored subject ID
bind the lookup; a relation supplies its stored object ID for the second
lookup. The view reads the stored survivor mapping of
[D181](entity_survivor_mapping_design.md#71-the-survivor-view): every
endpoint's survivor, its own when it has no redirect, is one primary-key
probe of `entity_survivors`, maintained in every redirect's own transaction. Missing
seeds, dangling targets, cycles and foreign hops yield no survivor, exactly
as the per-row recursive walk this replaces (D163's shipped execution, now
the test oracle). `v_graph_survivor` projects the same view in its existing
two-column shape. Apply the shared `entities_current` check to the
resolved endpoints as above.

#### Evidence-driven D140 time gate

Use the same typed `fact_in_scope` predicate in scoped or keyed P1
nomination, batch confirmation of the broad index cursor, final fact
confirmation and contradiction membership. Apply it per candidate in the
same D142 snapshot and scope before each eligible cut. Keep the broad
cursor on its existing D142 index path. Reuse the existing
ranking, tie breaks, filters, budgets, and presentation of confirmed facts.

For current belief, use correlated `LATERAL (... OFFSET 0)` lookups in
this order for both fact kinds.

1. Bind raw evidence by deployment and fact ID, with the requested stance.
2. Bind `chunk_claims` by that evidence row's deployment and claim ID.
3. Bind `chunks` by the occurrence's deployment and chunk ID.
4. From the chunk, bind the version and `document_version_scope` by
   deployment and version. Require the chunk's representation to be the
   version's current reading. For undeclared lineages, any live version
   satisfies the time check. For periodised lineages, require a selectable
   version whose in-force interval overlaps the inclusive `TextScope` window.

Pass when a supporting occurrence qualifies, or when there are zero raw
`supports` rows and an occurrence of either stance qualifies. Place
`OFFSET 0` **inside** the raw-support `NOT EXISTS` with the fact ID,
deployment and stance, so the planner cannot hash unrelated evidence.
Support outside the scope, including in a deleted version or replaced
reading, still disables the either-stance branch. Empty evidence fails.
Source membership and time scope are independent tests on the fact. One
evidence link can provide source membership while another supplies the
in-scope occurrence.

The pinned-belief ledger path and reconstructed identity use their existing
authorities. The pending-lineage counterfactual in §4.2 supplies freshness
metadata only.

Use the existing indexes under normal join planning. A fact ID selects one
evidence hash leaf. `ix_chunkclaims_claim` and the `chunks_pkey` prefix
can probe each retained range leaf for a known claim or chunk ID. Enforce
the deployment and any document comparison inside each chunk probe with
`IS NOT DISTINCT FROM` on the non-null coordinates. This leaves `chunk_id`
as the index search key even when sparse statistics cost a deployment or
document index as a point lookup. For a
fact with `E` evidence rows and `O` matching occurrences, a stance probe
uses at most `E × P_occ + O × P_chunk` such probes, where each `P` is
that table's retained leaf count. The base `claims` key is unpartitioned.
This removes the unrelated-chunk multiplier seen in the hosted plans.
[Hosted evidence](../analysis/evidence_driven_fact_eligibility_20261127.md#hosted-workload-and-paired-prototype)

#### Consumers and exact scope

| Consumer | Required integration |
| --- | --- |
| `facts_visible_history` | Explicit eighteen-column projection of the full authority; same rows, types, counts and values |
| `fact_claim_evidence_live`, `evidence_lineage`, `v_memory_page_citation_visible`, `changes_visible` | Keep complete membership through `v_memory_fact_visible`; audit whole-row projections, preserve all public values and do not add a second source/endpoint truth query |
| Scoped and keyed nomination, broad fact loop and scored fact search | Qualify source and endpoints with `fact_eligibility_ctes` and fetch indexed rows by eligible key with `_fact_indexed_relation`. Apply the existing kind, time, evidence, model, filter and coverage predicates |
| `_CONFIRM_FACTS_CONTEXT_BY_KIND` | Join eligible facts back to the input nominations. Emit one row per eligible nomination, including repeats, with its original `WITH ORDINALITY` rank |
| `_FACTS_CONTEXT_CONTRADICTION_MEMBERS` | Enumerate matching group fact IDs with current time predicates, then shared endpoint qualification; exact existing group count/member semantics, same deadline, no invented group cap |
| `graph_queries.py`, SQL sandbox `nomination.py` | Preserve complete public authority for graph traversal/sandbox SQL; use shared builder where they call bounded native fact nomination. No private helper becomes caller-reachable |

Register the new helper in `AUTHORIZATION_HELPER_VIEWS`, revoke PUBLIC and all
query-role grants, and assign `rememberstack_view_owner`. Its AST becomes a
hashed dependency; it is absent from public discovery/reachability.

A scope within the 50,000 raw-row budget may still have expensive
source qualification or many distinct
endpoints. It must finish within the configured operation deadline or return
the existing explicit deadline boundary. This change neither recalibrates
that budget nor claims it bounds every physical row access. The worst case
is a required measured test; unresolved fact deadlines fail acceptance.

## 5. Filtering and ranking paths

Keep the existing hybrid strategy, with shared eligibility on each path:

- **Bounded scoped searches:** enumerate their complete bounded raw candidate
  scope through relational predicates, apply full source/endpoint eligibility,
  then rank by the existing exact vector/lexical score and coverage order.
  Relations can obtain endpoint matches through separate indexed subject and
  object branches with ID deduplication; same-subject/object does not double
  count. Scope work beyond the existing bound returns an explicit boundary.
- **Broad searches:** retain D142's attested HNSW/BM25 nomination cursor,
  applicable scalar/membership `WHERE` filters, disjoint fetches, canonical
  score rules, tie handling and unchanged finite limits. Confirm each batch
  against the same eligibility contract, sharing endpoint work within it.
- **Final hydration:** use the candidate-ID constrained, fully eligible row
  source and retain every returned count, source, clock and coverage value.

All eligibility predicates apply before the eligible top-k is chosen. Do not
return the first k raw neighbors and filter afterward. Do not add an unbounded
exact fallback, retry loop or second scoring generation to hide a short result.
ANN recall remains approximate; `k_filled` does not prove global exact vector
top-k. Existing early-stop reasons remain visible and are not converted into
`known_empty`. Rewriting index/continuation policy, changing its numerical
thresholds or adding a new public exact-search mode is outside this change.

## 6. Implementation contracts and migration

The original D153 migration contract records the transition from
`p9_46_0067`. The D163 migration uses §6.1.

- Add simple typed SQL builders at the engine-owned core/spine boundary.
  Source/presentation authority is the new private helper; only the small
  endpoint conjunction is assembled at runtime and pinned to the migration.
  Variable table/column fragments are internal enums/literals. Every SQL path
  binds deployment and IDs normally.
- Replace the per-row claim/chunk coverage aggregates and obsolete callers
  in the same change. Keep no feature-flagged old SQL path or hidden fallback.
- Install private fact projection/wrapper and entity-provenance view changes
  through a new Alembic migration. Historical migration files remain immutable;
  the working runtime/source manifest has one current authority definition.
- Keep private helper ACLs/ownership consistent with the existing query-space
  design: not part of `memory_v1`, no grant to PUBLIC or the query role, and no
  new route around the public SQL sandbox's reachability checks.
- Correct the existing source-manifest gap: `source_definitions.py` currently
  hashes the pre-D140 fact helper instead of the widened deployed definition,
  and omits `v_memory_claim_carried_periodised`. Register that carried-claim
  helper and the actual widened `v_memory_fact_claim_live`/fact authority text
  as hashed dependencies, with private ACLs/ownership. Re-emit the widened
  `v_memory_fact_claim_live` body as literal current migration DDL, unchanged
  semantically; hash that literal, not a stale pre-D140 definition. Do not claim a complete
  dependency hash while leaving that gap unresolved.
- Register changed authored DDL in query-space source definitions, regenerate
  the canonical manifest/deletion matrix where affected and exercise normal
  saved-query revalidation. Published view and every column comment remain
  explicit literal migration output, including `facts_visible_history`.
- Update `catalog_contract.py`'s `EXPECTED_INDEXES` and `EXPECTED_VIEWS` for
  the new index/helper. Move the single current schema-head pins in
  `storage_capture_guard.py` and `storage_capture_catalog.py` from
  `p9_46_0067` to the actual new head; do not add an old-head fallback. Qualify
  D152 capture guards, resource classification/inventory and index allocation
  at that head. The new index changes retained physical allocation. Public columns/types remain stable, but a changed
  public view AST is a real query-space identity change, not an unchanged pin.
- Update current LoCoMo surface pins if their qualified manifest changes;
  preserve frozen historical profiles and results. New validation/answer runs
  record their actual source and execution identity; do not edit old fingerprints.

No converter, structurer, extractor, resolver, normalizer or embedding generation
changes. No new paid-product key, source identity or source-origin input.
Existing documents, claims, facts and vectors are reused without ingestion.
D56 remains unchanged. A schema/read-path migration does not authorize a
paid rebuild or relabeling existing ingestion metadata.

### 6.1 D163 migration

*Historical: the migration D163 shipped. [D181](entity_survivor_mapping_design.md#10-installing-it)
later replaced the survivor view's walk with the stored mapping.*

Start from the deployed archive-aware `p9_55_0076` schema. Use separate
Alembic revisions in the following upgrade order.

1. Replace `v_memory_entity_survivor` with the walk directly over `entities`
   and update its comment to describe the deployment-scoped walk.
2. Replace `v_graph_survivor` with a projection of the memory survivor view.
3. Create the private keyed claim history lookup.

Downgrade in reverse order, restoring the deployed definitions and the
original adapter comment with `v_memory_entity_survivor`. Before D163
publishes its hash, both survivor views must serve previous-release readers
between commits in either direction under D160.
Replacing a dependency and its caller together can deadlock a reader
holding the caller's lock and waiting on the dependency. Commit each
replacement before acquiring the next exclusive view lock. Under D161 the
runner holds its migration session lock across commits and retries
`55P03` from the last committed revision. Remove
`migration_lock_timeout_seconds = 60` and its comment from the shipped
`alembic.ini` so the runner's three-second lock wait applies to the advisory
lock and DDL.
[D160 and D161](packaging_distribution_design.md#61-migration-compatibility)

Preserve owners, grants, column contracts and other comments at each step.
Register changed definitions as hashed dependencies with the existing
private helper ACLs. Refresh affected manifest and deletion metadata and
advance the catalog and D152 head pins.
Reuse stored documents, claims, facts and vectors under D56.

Run the incoming release's `alembic upgrade head` while the previous release
serves. The previous manifest hash remains authoritative through every DDL
commit. Once the schema reaches head, drain the previous-release readers and
run the incoming release's `setup`. It publishes the new hash and moves
active saved-query versions to `pending_revalidation` in one transaction
before the incoming API serves. Customer saved-query versions resume
execution once revalidated and active under the existing registry rules.
[Saved-query registry](open_query_space_design.md#5-saved-query-registry)

After D163 publishes its hash, stop admitting D163 reads and drain its
readers before reversing any DDL. The first reverse revision removes
`v_memory_claim_history_by_id`, which D163 native reads use. Run
`alembic downgrade p9_55_0076` with the D163 release. At that revision, run
the previous release's `setup` before bringing its API back into service.
Setup republishes the previous hash and moves customer versions active
under D163 to `pending_revalidation` in one transaction. Those versions
resume execution once revalidated and active under the restored hash.

For deployments using D152, pause new storage captures and drain in-flight
captures before running Alembic in either direction. The previous collector
refuses new captures as soon as the first D163 upgrade revision commits.
Keep capture paused through any migration retries. After the target head
commits, install its allocation guard and catalog reader through the existing
operator path, then resume with the collector and profile qualified for that
head.
[D152 storage capture](storage_capture_consumer_design.md)

## 7. Failure, security and operational behavior

All reads remain bounded by configured pool admission and operation deadlines.
Per-ID lookup boundaries must not disable timeout/cancellation propagation.
If a scope exceeds its finite bound or SQL cannot complete, return the existing
explicit incomplete boundary. Source/public view predicates are never weakened
to turn a timeout into a successful-looking result.

Materialized membership is private to the statement/snapshot. A later request
sees deletion, merge, reading or evidence changes through its new snapshot;
there is no invalidation service or stale cross-request cache. Unsupported
historical combinations remain errors. A migration failure stops setup under
the existing native locking contract. No rollback orchestration, retry trigger,
new recovery coordinator or automatic DLQ reset is introduced.

Native full-store snapshots and original answers remain protected before
operational validation. Prototype and production results have separate
provenance. The unrelated partial-ingestion failure in the active campaign
must not be relabeled a retrieval failure or silently marked ready.

## 8. Economics and alternatives

No new model/provider calls, persistent search copy or per-document paid work
is introduced. Request-local ID/coverage materialization uses PostgreSQL memory
and may spill; keep projected fields narrow and inspect temp block usage.
Work grows with actual bounded scope/provenance, not just requested k.
Exact ranking 50,000 1,536-dimensional vectors still examines 76.8 million
components. Do not claim it is free or make all-project exact scans the default.
No customer price or cost saving is established by the current single-reader
measurements; eight-reader CPU/memory measurements qualify the resource effect.

Rejected alternatives:

- Removing source/entity validation changes which data is visible.
- Adding `WHERE` text alone leaves view expansion/join ordering unbounded.
- Per-ID fences alone did not fix the measured repeated-entity cases.
- Materializing every eligible project row recreates full-corpus work.
- Persistent activity flags need an atomic propagation contract for
  deletion, versions and merges. D153's physical changes did not add one.
  [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) (2026-12-11) supplies that contract ([read performance §5.2](read_performance_design.md#52-the-maintenance-contract)) and makes stored liveness
  the expected remedy wherever a supported read's per-row work would
  otherwise grow with the deployment.
- A larger deadline masks repeated work, and another model/reranker does not
  repair SQL eligibility execution.

## 9. Acceptance and approval gates

The required Claude Opus design approval is recorded in the linked round-3
review; prior blocking reviews and inputs are retained alongside it. The
following gates describe the original D153 implementation. D163 has its own
qualification in §9.1.

1. **Independent complete oracle:** build a dedicated database by migrating
   the repository to **`p9_46_0067`**, including D140's real widened helper
   definitions, and use identical seeded/cloned data. A test-schema copy is
   allowed only if mechanically generated from that database's `pg_get_viewdef`
   output with complete dependency closure, never hand-picked migration
   constants. Keep pre-change native statements in test code only. Include
   facts whose only visible evidence is a carried periodised claim after
   origin-version deletion. Never compare a new view against itself or keep
   an old runtime fallback. Compare all columns/counts on deterministic
   randomized fixtures and complete retained-store candidate sets on isolated
   copies. Protected original stores remain read-only. A long reference may
   use a separately recorded longer bound or stable batches; a truncated
   oracle proves no full equality.
2. **Visibility/time matrix:** current and superseded testimony, selected dated
   occurrences, changed readings, deleted lineages, forgotten/merged identities,
   older-version-only provenance, document-entity bridges, duplicate mentions,
   missing entity endpoints, self-relations, unknown/open windows, support
   withdrawal and contradiction-only facts. Include merge cycles, dangling
   redirects and un-merges; two deployments and a redirect through another
   deployment; multiple unsuperseded decisions with timestamp/ID ties and a
   latest decision moving to a non-member; mismatched mention/chunk document
   IDs; unready and replaced-but-ready readings; merged-away/inactive/invisible
   requested IDs; nullable claim IDs caused by invisible claims; non-current
   chunk versions; and periodised claims whose origin version was deleted.
   Test reconstructed-time paths and unsupported-combination errors as well.
3. **Actual-plan work:** coverage and endpoint visibility do not run once per
   candidate sharing an entity; coordinate lookups stay tied to their input
   IDs. Add a large document with many mentions in other chunks, large
   unrelated entity/chunk/version sets, millions-of-document bridge strata,
   at least 120 monthly partitions plus the default, and entities whose early
   decisions reference invisible versions. Add many current mentions unrelated
   to the requested entities to cover entity-driven nomination as well as
   candidate hydration. Unrelated row counts must not multiply probe work. Report the
   accepted linear partition-probe/planning overhead separately; do not claim
   partition-independent work. Verify unrequested counts are absent from
   identity/ID plans. Assert work/cardinality bounds, not a planner node name.
4. **Full native operations:** both affected fact and claims/chunks operations
   finish without a deadline boundary on retained stores under the original
   production budget, with frozen-vector SQL comparison under a stricter
   recorded 20-second diagnostic bound. An unresolved fact path means the
   retrieval fix is incomplete, even if claim coverage improves.
5. **Concurrency and failure:** eight simultaneous reads, source changes
   between snapshots, deletion/merge after one read begins, admission saturation,
   timeout/cancellation, no leaked connections or stale proofs, unchanged
   early-stop accounting and no second nomination scoring generation.
6. **Integration/provenance:** migration, manifest and ACL/reachability checks,
   normal saved-query revalidation, relevant PostgreSQL/surface/adapter suites,
   required CI, zero provider calls during SQL qualification and no ingestion.
   Qualify the migration session lock across autocommit, populated leaf-index
   build/attach, invalid own-index interruption, mismatched-object rejection
   and new-partition index inheritance. Verify updated physical catalog/head
   pins and D152 capture guards/resource allocation at the new head. Verify
   the widened D140 dependency ASTs and carried-claim helper are actually hashed.
   Publish actual limits and risks.

A full LoCoMo answer/judge replay can follow the merged, qualified fix using
the retained stores and original model/prompt policy, with separately saved
answers and verified GCS backups. It cannot be used in place of eligibility
or concurrency qualification.

### 9.1 D163 fact-path qualification

**Equivalence oracle.** Verify and restore the LoCoMo conv-26, conv-30 and
conv-47 backups in isolation on their recorded PostgreSQL versions. For each
PostgreSQL 19 restore, record the backup and its Alembic revision. Use
PostgreSQL 18 `pg_dump --schema-only --format=custom` on a reference database
at that revision with the source's partition bounds. Rename the disposable
reference after dumping so the restore can recreate its original name in the
same isolated cluster and reuse its query and graph roles. Stop on any restore
or copy error.

1. Run `pg_restore --create --section=pre-data --exit-on-error` with
   `--dbname` pointing to a separate maintenance database. This restores
   the database and its access privileges and creates the tables and
   partitions before the foreign keys. Preserve object owners and grants.
2. Load the retained application rows and vectors, plus the source's
   `public.part_config` rows for the restored range parents with text `COPY`
   and explicit writable columns. Keep the original current pointers,
   Alembic revision row and sequence state.
3. Apply `pg_restore --section=post-data --exit-on-error` to the staged database
   to build indexes and install triggers and constraints. Verify its access
   privileges match the reference and the partition configuration rows
   match the source. Compare row counts and key-ordered row and vector
   hashes with the source. Verify that each current-version and
   current-reading pointer matches the source, including nulls, and that
   populated pointers name versions of their own lineage or readings of
   their own version.

Run `alembic upgrade p9_55_0076` on each PostgreSQL 18 fixture. Verify the
recorded revision and the required `pg_partman` parent names, control columns
and intervals. Connect as its `rememberstack_query_<database>` login and read
`memory_v1.facts_visible_history` successfully. For preflight and sandbox
reads, verify that the login sees the live backend of the session that checked
the revision. Physical copies can have the same database name and system
identifier. Prepare the hosted-shaped fixture at the same head.
[Partition catalog check](../../src/rememberstack/spine/catalog_contract.py#L621-L638) ·
[Retained-store evidence](../analysis/evidence_driven_fact_eligibility_20261127.md#retained-store-oracle)

Take two physical copies of each fixture's stopped PostgreSQL 18 cluster with
its HNSW indexes intact. Run the deployed gate on one copy and upgrade the
other to D163.
Use identical query vectors, filters, read instants and cursor settings. For
the broad path, require matching ordered raw `(fact_id, distance)` batches per
fact kind before eligibility filtering to qualify the ordered top `k` comparison.

Capture the SQL gate rows before result limits or client-side deduplication.
Require empty `EXCEPT ALL` differences in both directions so duplicate rows count.
Compare `(fact_kind, fact_id)` at each eligible cut, including broad batch
confirmation and agreement between stages on the same inputs. Include
`distance` in scoped and keyed nomination and `coverage` when entity-scoped.
Compare every SQL column from each batch of native final confirmation before
`facts_context` applies its result cap. Include `coverage` and `nomination_rank`.
Require the same ordered top `k` with the normal limits.
For each native read, compare the contradiction member SQL rows before the
member cap. Compare the co-members in response order and the reported
`returned` and `total` counts for each selected fact. Exercise groups of both
fact kinds with eligible and out-of-scope members.
Run the baseline to completion with a recorded diagnostic timeout if needed.

- Include observations and relations with multiple qualifying evidence links.
  Retain the repeated-nomination regression with one row per eligible rank.
  [Repeated nominations regression](../../src/tests/spine/test_d153_eligibility_pg.py#L718-L743)
- Include a relation whose distinct stored endpoints resolve to one requested
  anchor. Require coverage of one at nomination and final confirmation. Pair
  it with a nearer eligible fact matching that anchor and require that fact to
  win at `k=1`.
- Cover D140 `current`, `at`, `overlap` and `history` with disjoint periods,
  exact boundaries, retractions, a cleared declaration mode and an earlier
  belief pin. Include undeclared historical support, an unready in-force
  edition with an older readable version, a replaced reading, version
  deletion, archive/forget and carried claims with a missing origin or
  several occurrences. Test a sole carried occurrence in a different
  document in the same deployment, with a same-document positive control.
- For each kind, include a fact with two `supports` links. One has a visible
  historical origin in a periodised lineage with all its occurrences outside
  the read scope. The other has a deleted origin version but a reused occurrence
  in the current reading of a live version of the same undeclared lineage.
  Check that the first link alone qualifies for source membership and the
  second alone supplies in-scope support. Require the fact to pass scoped and
  keyed nomination, broad batch confirmation and final confirmation.
- Include absent evidence, contradiction-only evidence, and raw support
  outside scope with an in-scope contradiction. Check D118 time filters,
  high-ranked ineligible facts and pending-lineage freshness. Keep the D159
  regression for a fact still supported by another document when a pending
  or deferred withdrawal review on an archived claim becomes moot. Check
  that it applies again on unarchive and that reviews on active claims
  still apply.
  [Archive regression](../../src/tests/workers/test_lifecycle_reconciliation.py#L2255)
- Compare resolved endpoints on valid chains, including self-relations,
  invisible endpoints, merges and unmerges. Test cycles, dangling and foreign
  hops. In a separate corrupt-store fixture, A → B → A passes the old
  adapter's seed/terminal deployment check but fails at the foreign hop in
  D163, excluding the dependent fact. The redirect foreign key prevents
  this chain on valid stores.

**Executed work and latency.** Use PostgreSQL 18 on 2 vCPU / 4 GB with
normal join planning and fixed vectors. Inspect custom and generic plans
with sparse and refreshed statistics. Vary unrelated rows, retained leaves
and candidate evidence fanout independently. Check one evidence leaf per
probe in the raw-support absence test and separately in source membership
when neither claim arm qualifies. Check keyed origin work as chunks grow
in the same document, with and without qualifying carried evidence. Check
claim/chunk-coordinate probes and one seed plus one keyed lookup per hop
for both stored relation endpoints. Report planning, buffers and leaf work.

Run uninstrumented SQL including planning and native `facts_context`
under the existing budgets (`k=50`, candidate depth 200, at least 40 warm
samples per stratum). Run standalone batches through P1's ranked-read connection
and record its effective JIT and parallel-worker settings. Record p50/p95 and
completion. These are qualification targets for warm single-reader p95.

| Store | P1 confirmation | Native wall time |
| --- | --- | --- |
| Hosted shape, 812 chunks and ten range leaves, 804 observation and 535 relation inputs | ≤1 s per batch | ≤5 s |
| 300k and 3M chunks, ten range leaves, fixed candidate evidence | ≤2 s | ≤10 s for broad and bounded scoped reads |
| 120 monthly leaves plus default, same candidates and evidence | ≤5 s | Existing operation deadline |

Before timing, count the case deployment's chunks and check the actual leaves
of both `chunks` and `chunk_claims`. The ten-leaf runs use nine monthly leaves
and the default. Verify that the 120-month run matches a ten-leaf reference
in chunk count, candidate IDs and their evidence links and claim occurrences.
Each batch must resolve to the declared number of distinct facts of its kind
with nonzero embeddings for the case model and fact input policy. Require an
eligible fact with supporting evidence in each batch and an eligible fact in
the native scoped read before timing.

Measure a scope with 50,000 raw fact rows and many distinct visible endpoints.
Count those endpoints after source and endpoint qualification and require the
native read to complete. Count the raw facts before qualification, including
facts attached to entities absorbed by the requested survivors. Add one raw
fact to that scope and require the `entity_scope_too_broad` response at 50,001.
For the shared view dependency, check broad `claims_visible_history`,
`claims_live`, `facts_current`, `fact_claim_evidence_live` and `evidence_lineage`
reads without ID filters. Also run the BEAM predicate counts, corrected
`fact_label AS label` sample and live-claim sample with their trailing
`LIMIT` removed and their ordering clauses intact. Run these diagnostic reads
as the query login in one repeatable-read snapshot per copy of the same frozen
store. Bind the installed `facts_current` statement clock to `case.evaluated_at`
for both releases. This fixes both which facts qualify and the reported time
in the broad fact read and supplies the same fact source to BEAM.

Compare the complete results with every output column using `EXCEPT ALL`
in both directions. Each duplicate contributes to its row's count, and
row order is irrelevant. Two predicates tied for the last place of the
shipped 25-row aggregate can appear in either order and either can be cut
off. The complete result includes both and proves equality of the candidates
available to the limited query.

Record executed plans and typed completion for the broad statements under
the existing interactive sandbox limits as corpus size, evidence fanout and
partitions grow independently. A paired timeout records matching deadline
behavior. Full row equivalence requires the complete diagnostic export.
Time the shipped BEAM predicate aggregate and the corrected fact sample with
their limits. Use the query login's effective JIT settings and pace interactive
requests under the rolling quotas. Report admission failures and time only
executed queries.
[BEAM SQL](../../benchmarks/rs_harness_beam/answer_agent.py#L51-L68)

**Migration check.** On a populated store, run `alembic upgrade head` and
`alembic downgrade p9_55_0076` with the incoming release's shipped `alembic.ini`
while the previous manifest is authoritative. After every DDL commit, run an
active customer saved query on `facts_visible_history` through the
previous-release API and require its expected rows and the previous hash.
Run the previous-release one-hop read through the graph role after every
DDL commit in both directions and require its expected rows.

In each direction, hold a reader's lock on `v_memory_entity_survivor` and
require its replacement to report `55P03` at the three-second lock timeout.
Use a test-only event barrier at the retry log to pause before the next lock
attempt, with the shipped timeouts. While the retry is paused and the first
reader still holds its lock, run the same saved query through a second
previous-release reader under the normal 250 ms interactive lock limit.
Require the expected rows and previous hash, then release the first reader
and unblock the retry. Verify that it reaches its target from the last
committed revision with zero `40P01` deadlocks. Check definitions, grants,
comments and gate rows at each head.
[Existing retry synchronization](../../src/tests/spine/test_migrations.py#L244-L284)

Upgrade again, drain the previous-release readers and run the D163 release's
`setup`. Verify that the new hash and the query's `pending_revalidation`
state become visible together. Require the D163 API to return
`saved_query_revalidation_pending` before revalidation. Revalidate the same
version with activation authority, then require it to be active and return
the expected rows under the new hash.

With that version active under D163, follow the post-publication downgrade
in §6.1, including the drain before reverse DDL. Verify that the registry
still holds the D163 hash at the restored schema. Run the previous release's
`setup` and check that its hash and the query's `pending_revalidation` state
become visible together. Require `saved_query_revalidation_pending` through
the previous API. Revalidate with activation authority on the previous
release, then run the same active `(query_id, version)` through that API
and require the expected rows and the previous hash.

On a D152-enabled fixture, verify the previous collector refuses a new capture
after the first D163 commit. Verify the incoming collector completes a capture
after the final revision and helper installation.

#### Follow-ups (not part of D163)

- LoCoMo and BEAM benchmark admission, protected restores and checkpoint/resume guards.
- Full-hydration lookup bounds for live evidence, `support_state_current`/`review_queue` and representative rows.
- Reader-visible SQL metadata and full rendered-input replay parity.
- General benchmark checklist edits.

## 10. Binding authority and delivery record

D153 adopts this design after the owner's requested Opus approval. It amends
D149's physical provenance/confirmation work and D23's UUID-derived pruning
assumption, while preserving their other rules. The corresponding current
contracts are reconciled in P1 search §8.3–8.5, entity identity §7, query space
§3.3/§6, and PostgreSQL schema identifiers/§12. Both earlier decision entries
carry the amendment. The superseded proposal is removed rather than kept as
an alternative runtime or architecture path.

Accepted design is not evidence that implementation ships. Delivery sequencing
and qualification are tracked in [the delivery plan](../plans/shared_retrieval_eligibility.md)
and PR evidence. Absolute throughput, eight-reader resources and temporary spill
usage are recorded observations; semantic, structural-work, cancellation,
isolation, native-query completion and integration gates are mandatory.
