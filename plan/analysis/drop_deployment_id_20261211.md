# Dropping the constant `deployment_id` from the data tables

*Analysis for [D182](../../decisions.md#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does).
Non-binding. Measured on a database migrated to head `p9_75_0096` on
2026-12-11.*

## 1. What D68 left behind

D68 made one PostgreSQL database hold one deployment, and D69's bootstrap
refuses to set up a second deployment in a database that already holds one
(`DeploymentConflictError`). D68 nevertheless kept a `deployment_id` column on
every table. Inside one database it always has the same value, so it
distinguishes nothing. It was kept as a "stable identity" and as "defense in
depth": composite keys such as
`FOREIGN KEY (deployment_id, doc_id) REFERENCES documents (deployment_id, doc_id)`
would make a row pointing at another deployment's document unrepresentable.
That case cannot occur: another deployment's documents are in another
database.

What the column costs, counted from the catalog at head:

| Object | Count with `deployment_id` |
|---|---|
| Tables (excluding partitions; 7 more are pg_partman templates) | 98 |
| Primary keys | 34 |
| Unique keys | 37 |
| Foreign keys | 140 (64 of them only point at `deployments`) |
| Other indexes (all btree, except two GiST) | 105 |
| Indexes whose first column is `deployment_id` | 175 |
| Views (`memory_v1`, private helpers, graph internals) | 44 |
| Functions | 16 (7 public `memory_v1` functions) |

Engine code mentions it about 6,600 times in 225 files; 69 migrations mention
it.

Three costs follow:

- **Index order.** A btree index on `(deployment_id, created_at)` gives rows in
  `created_at` order only to a query that fixes `deployment_id`. The engine's
  own queries always bind it, but a customer's agent writing SQL against
  `memory_v1` has no reason to, and gets a scan. UMC #1648 had to add
  `deployment_id = $1` to the console's document list for this reason.
- **Space.** 16 bytes in every row and in every entry of 175+ indexes.
- **Complexity.** Composite keys, longer joins, views that carry a column
  whose value never changes, and a parameter threaded through most of the
  Python call graph only to be bound into SQL.

## 2. Risk checks

**Does any database or schema hold two deployments?**

- *Production and self-host.* No. Self-host setup calls bootstrap with
  `sole_deployment=True`, which refuses a second deployment. The bootstrap API
  without that flag accepts one, and the P1 adapter tests
  (`test_postgres_p1.py`) use it; no production path does. After D182 the
  `deployments_one_row` index refuses a second row for every caller and the
  flag goes. Self-host has no schema-per-deployment mode either: the query space lives in
  fixed schemas (`memory_v1`, `rememberstack_graph_internal`) and the query
  roles are named after the database (`rememberstack_query_<database>`), so
  two deployments cannot share a database even in different schemas. "Instance
  or schema" in D68 is in practice "database".
- *Hosts with several deployments in one process* (D147) keep each deployment
  in its own database; `test_two_deployment_contexts_pg.py` proves it with two
  databases. That routing keeps its deployment identity. Today `run_task`
  also compares each processing row's `deployment_id` with the context's; with
  the column gone, each context instead checks its database's `deployments`
  row once, through each of its engines (main, graph, retrieval), before it
  serves or claims work, so a host that hands a context the wrong database
  gets an error rather than another deployment's data. The SQL sandbox
  connects by name to the database the main engine verified, and every
  query-role connection it opens must reach the same cluster (system identifier) and
  database (OID) as the main engine, so a same-named database on another
  cluster is refused. The local `remember ops … --deployment` commands, which
  relied on per-row filters such as the forget records', instead compare the
  flag with the database's `deployments` row before acting.
- *Tests.* A few tests insert a second `deployments` row by hand to prove that
  one deployment cannot see the other's rows (for example
  `test_another_deployments_documents_are_not_visible`,
  `test_d153_eligibility_pg.py`, `test_perimeter_state.py`,
  `test_postgres_p1.py`). They test a
  topology that cannot exist after D182 and are removed or rewritten.
- *Benchmarks.* LoCoMo, D140 and P1 benchmarks bootstrap one deployment per
  database. Their direct SQL names the column (the LoCoMo identity snapshot
  and pre-ingest attestation, the D140 and P1 seeders) and changes in the
  implementation pull request.

**Partition keys.** None uses it. The seven monthly RANGE tables partition on
`created_at`, `decided_at` or `occurred_at`; the three HASH tables on `doc_id`,
`observation_id` or `relation_id`. Their primary keys still contain the
partition key after `deployment_id` leaves. The seven pg_partman template
tables, one per monthly table, carry the column and drop it too.

**Object-store paths.** Most keys are built from document, content and lane
identifiers. The knowledge planner and writer transcript keys include the
deployment ID (`<prefix>/<deployment_id>/…`) and are stored as locators; they
keep that format, with the ID from the deployment context. Buckets are per
deployment and named in the `deployments` row, which keeps its identity.

**Persisted identities derived from it.** Some stored values are computed
from the deployment ID: the forget `source_identity_hash`, the deterministic
discard IDs (`uuid5(…, f"{deployment_id}:{key}")`), eval canary and golden-pair
IDs and identity-convergence slot targets. Changing their inputs would stop
new computations from matching stored rows (for example a forgotten document
could be re-admitted), so they keep the deployment ID as an input, taken from
the deployment's settings.

**Advisory locks.** Lock keys such as `f"{deployment_id}:identity-epoch"`
include the deployment ID. PostgreSQL scopes advisory locks to the database,
so the prefix adds nothing to a transaction-scoped lock, which cannot outlive
the switch: the migration waits for open transactions, and afterwards a
previous-release statement fails. A session-held lock can outlive it: corpus
publication, the knowledge commit lease, the fact-label locks and the D140
belief watermark hold one across object-store, git or provider calls. Those
keys keep their text with the ID, and so does the transaction lock that shares
the belief key, so a previous-release holder still excludes the new release.

**UMC native capture.** `infra/capture/native/*` in UMC holds the released
schema definition: the relation list and a digest of the engine's
`catalog_contract.py`. No file names `deployment_id`, but the digest changes
with the catalog contract, and the pin-update workflow regenerates these
files. In the engine, `storage_capture_guard.py` and `storage_capture_catalog.py`
pin the Alembic head and the catalog reader selects the column; the
implementation moves the pins, rewrites the reader and regenerates the capture
fixtures and profile. As after every migration (D152), capture pauses while
Alembic runs and resumes once the new guard, reader and profile are installed.
UMC also binds `deployment_id` in console SQL
(`web/src/lib/memory/memoryQueries.ts`) and a provisioning check; both change
in the same pin update.

**Saved queries.** A stored saved query that selects or filters on the column
fails when the registry revalidates it against the new manifest. The engine
has no customers; the shipped examples are re-authored.

**Rollout.** UMC migrates every Project database before it replaces the
serving code. In that window the previous release's statements name a column
that no longer exists and fail; their transactions roll back and the work is
retried by the new release. A previous-release process in the middle of
object-store or provider I/O keeps its session-held lock until its next
statement fails, so the new release cannot run the same exclusive work
beside it; an object it wrote is left unreferenced, as after any failed
attempt. No stop step is needed. D160 forbids this for an ordinary release; D182
takes the same exception D167 took, for the same reason (no production
customer).

**Verdict: go.** Nothing physical depends on the column, and every real use
of the deployment's identity can read it from settings or the `deployments`
row. The one guarantee the column gave for free, that a context pointed at the
wrong database finds nothing of its own, becomes an explicit per-context
check.

## 3. Alternatives considered

- *Only rebuild the indexes without the leading column.* Fixes the order for
  callers that do not bind it, keeps the space, the composite keys and the
  column that every query must remember. This was the interim direction for
  the read-performance work; D182 subsumes it.
- *Keep the column in views as a constant, or keep it on tables but out of
  keys.* Compatibility layers for consumers that do not exist.
- *Publish `memory_v2`.* The right tool once someone depends on `memory_v1`;
  today it would duplicate every view for nobody.
- *Fold the five one-row state tables into `deployments`.* Possible, but it
  moves unrelated state and code into one table. A `singleton` primary key
  keeps each table where it is.

## 4. Migration shape

One Alembic revision on top of the head at merge time, in one transaction:

1. Lock `deployments` and every table being changed (partitions included)
   against writes until commit. Refuse when `deployments` has more than one
   row, or when any row of a table being changed carries a `deployment_id`
   other than that row's (not every table has a foreign key to
   `deployments`); with no `deployments` row, every such table must be
   empty. Then add
   `CREATE UNIQUE INDEX deployments_one_row ON deployments ((true))`.
2. Record the owner and grants of every view and of every function that will
   be rewritten, then drop the views (dependents first) and the functions
   whose signature or result changes. No trigger depends on those: PostgreSQL
   does not track calls inside a function body. The trigger functions keep
   their signatures and are replaced in place in step 9 with
   `CREATE OR REPLACE`, so their triggers (the deferred D140 scope triggers,
   the document-binding trigger, the saved-query immutability trigger) stay.
3. Drop every foreign key that includes `deployment_id`.
4. `ALTER TABLE … DROP COLUMN deployment_id` on every table and partition
   template. PostgreSQL drops the primary keys, unique keys and indexes that
   contain the column with it; on a partitioned table the drop reaches every
   partition.
5. Add the five `singleton` keys.
6. Recreate each primary and unique key without the column. A key whose
   remaining columns equal the table's primary key is redundant and is not
   recreated.
7. Recreate each foreign key without the column, referencing the matching
   key; foreign keys that only pointed at `deployments` are not recreated.
   A key that was `NOT VALID` stays `NOT VALID`, and each keeps its
   `ON DELETE` / `ON UPDATE` actions.
8. Recreate each index without the column. An index that indexed only
   `deployment_id` under a predicate (for example
   `ix_documents_live ON documents (deployment_id) WHERE deleted_at IS NULL`)
   indexes the table's primary key under the same predicate. An index that
   becomes identical to a key or to another index is not recreated.
9. Recreate the views and then the functions from their new authored DDL and
   restore the recorded owners and grants, including the revocation of
   `EXECUTE` from `PUBLIC` where the old function had it, and column-level
   grants on the columns that remain (the graph role's `SELECT
   (entity_id, survivor_entity_id)` on `v_memory_entity_survivor`). The
   graph catalog's readiness check and repair use the same reduced column
   list. View definitions are collected into this
   one migration, which becomes the authored source the query-space manifest
   reads.

The DDL for steps 3–8 is generated once from the catalog of a database at
head and written into the migration as explicit statements, so a reviewer
reads every key it creates. Dropping a column does not rewrite the table:
the 16 bytes per row are reclaimed as rows are rewritten, while the indexes
are rebuilt compact immediately. The downgrade refuses; recovery is a restore
from the pre-upgrade backup.
