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
| Tables (excluding partitions; 6 more are pg_partman templates) | 98 |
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

- *Production and self-host.* No. Bootstrap refuses a second deployment.
  Self-host has no schema-per-deployment mode either: the query space lives in
  fixed schemas (`memory_v1`, `rememberstack_graph_internal`) and the query
  roles are named after the database (`rememberstack_query_<database>`), so
  two deployments cannot share a database even in different schemas. "Instance
  or schema" in D68 is in practice "database".
- *Hosts with several deployments in one process* (D147) keep each deployment
  in its own database; `test_two_deployment_contexts_pg.py` proves it with two
  databases. That routing keeps its deployment identity.
- *Tests.* A few tests insert a second `deployments` row by hand to prove that
  one deployment cannot see the other's rows (for example
  `test_another_deployments_documents_are_not_visible`,
  `test_d153_eligibility_pg.py`, `test_perimeter_state.py`). They test a
  topology that cannot exist after D182 and are removed or rewritten.
- *Benchmarks.* LoCoMo, D140 and P1 benchmarks bootstrap one deployment per
  database. They read the deployment identity from API responses, which keep
  it.

**Partition keys.** None uses it. The seven monthly RANGE tables partition on
`created_at`, `decided_at` or `occurred_at`; the three HASH tables on `doc_id`,
`observation_id` or `relation_id`. Their primary keys still contain the
partition key after `deployment_id` leaves. The six pg_partman template tables
carry the column and drop it too.

**Object-store paths.** Keys are built from document, content and lane
identifiers, never from `deployment_id`. Buckets are per deployment and named
in the `deployments` row, which keeps its identity.

**Persisted identities derived from it.** Some stored values are computed
from the deployment ID: the forget `source_identity_hash`, the deterministic
discard IDs (`uuid5(…, f"{deployment_id}:{key}")`), eval canary and golden-pair
IDs and identity-convergence slot targets. Changing their inputs would stop
new computations from matching stored rows (for example a forgotten document
could be re-admitted), so they keep the deployment ID as an input, taken from
the deployment's settings.

**Advisory locks.** Lock keys such as `f"{deployment_id}:identity-epoch"`
include the deployment ID. PostgreSQL scopes advisory locks to the database,
so the prefix adds nothing; all holders change together in one release.

**UMC native capture.** `infra/capture/native/*` in UMC holds the released
schema definition: the relation list and a digest of the engine's
`catalog_contract.py`. No file names `deployment_id`, but the digest changes
with the catalog contract, and the pin-update workflow regenerates these
files. UMC also binds `deployment_id` in console SQL
(`web/src/lib/memory/memoryQueries.ts`) and a provisioning check; both change
in the same pin update.

**Saved queries.** A stored saved query that selects or filters on the column
fails when the registry revalidates it against the new manifest. The engine
has no customers; the shipped examples are re-authored.

**Rollout.** UMC migrates every Project database before it replaces the
serving code. In that window the previous release's statements name a column
that no longer exists and fail; their transactions roll back and the work is
retried by the new release. D160 forbids this for an ordinary release; D182
takes the same exception D167 took, for the same reason (no production
customer).

**Verdict: go.** Nothing physical depends on the column, and every real use
of the deployment's identity can read it from settings or the `deployments`
row.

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

1. Refuse when `deployments` has more than one row; then add
   `CREATE UNIQUE INDEX deployments_one_row ON deployments ((true))`.
2. Record the owner and grants of every view and function that will be
   dropped, then drop them (views dependents first).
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
   A key that was `NOT VALID` stays `NOT VALID`.
8. Recreate each index without the column. An index that indexed only
   `deployment_id` under a predicate (for example
   `ix_documents_live ON documents (deployment_id) WHERE deleted_at IS NULL`)
   indexes the table's primary key under the same predicate. An index that
   becomes identical to a key or to another index is not recreated.
9. Recreate the functions and views from their new authored DDL and restore
   the recorded owners and grants. View definitions are collected into this
   one migration, which becomes the authored source the query-space manifest
   reads.

The DDL for steps 3–8 is generated once from the catalog of a database at
head and written into the migration as explicit statements, so a reviewer
reads every key it creates. Dropping a column does not rewrite the table:
the 16 bytes per row are reclaimed as rows are rewritten, while the indexes
are rebuilt compact immediately. The downgrade refuses; recovery is a restore
from the pre-upgrade backup.
