# Delivery plan: drop `deployment_id` from the data tables (D182)

Decision: [D182](../../decisions.md#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does).
Analysis: [drop_deployment_id_20261211.md](../analysis/drop_deployment_id_20261211.md).
Board ticket `fd73567a-d89b-46ba-bb1a-9705e0a6228f`.

## Steps

1. **Design pull request.** D182, its markers in D41, D67, D68, D69, D90, D93,
   D102 and D160, the analysis, this plan, and the tenancy contract in
   [postgres_schema_design.md §0](../designs/postgres_schema_design.md#0-conventions)
   and every binding design under `plan/designs/` (DDL, keys, function
   signatures, the graph-argument rule, examples), checked against a database
   migrated with the implementation's migration.
2. **Implementation pull request**, rebased on `main` immediately before it
   opens and again before it merges, so that every table and index that
   landed meanwhile is covered:
   - the head migration (analysis §4) and its PostgreSQL test on a database
     populated at the previous head;
   - engine SQL and Python: no data-table statement binds or joins on
     `deployment_id`; functions that only passed it to the database lose the
     parameter; the deployment identity uses (D182 item 2) read settings or
     the `deployments` row; session-held advisory-lock keys and the
     transcript object keys keep their text;
   - each deployment context checks its database's `deployments` row once
     at every entry point (serving, claiming tasks, the worker loop, meter
     receipts, standalone projection such as `project --plane p3`, identity
     convergence), every query-role connection the sandbox opens matches the
     main engine's cluster and database before it runs SQL, and local
     `remember ops … --deployment` commands match the flag against the
     `deployments` row; bootstrap loses `sole_deployment`;
   - `memory_v1` views and functions re-authored without the column, the
     query-space catalog and the checked-in manifest regenerated, shipped
     saved-query examples re-authored;
   - the storage-capture head pins and catalog reader, their fixtures and
     profile; the benchmark SQL (LoCoMo identity snapshot and pre-ingest
     attestation, which joins on `doc_id` and checks the deployment against
     `QueryResult.deployment_id`; D140 and P1 seeders; the P1 sweep reset,
     which relied on `TRUNCATE deployments CASCADE` and now names its
     tables);
   - `openapi.json`, the Python `remember` client, the TypeScript
     `@rememberdev/client` and the docs site;
   - tests: removed where they proved isolation between two deployments in one
     database; a schema test asserts that only `deployments` has the column.
   - Gates: `ruff format --check`, `ruff check`, `pyright`, the full PostgreSQL
     test suite and green CI.
   - The migration's run time on a synthetic database the size of the WriteIt
     Brain is recorded in the pull request.
3. **Release 0.23.0** from the prepared release branch with the version set to
   `0.23.0`. The changelog entry opens with a breaking-change warning naming
   the changed views, columns and functions, and telling SDK and SQL callers
   to drop `deployment_id` filters on data rows. One release at a time.
4. **UMC.** The console's browser-built SQL, the provisioning check and any
   tests or capture fixtures that name the engine column change together with
   the pin update to 0.23.0, so the console and the migrated Project databases
   switch in the same deploy. After the deploy, the Brain console reads are
   checked with UMC's Brain checks suite A (read-only).

## Coordination

Other engine work adds migrations in parallel. New tables and indexes do not
add `deployment_id`. Whoever merges a migration second rebases and re-parents
onto the new head. Rebuilding indexes without their leading `deployment_id` is
part of step 2, not separate read-performance work.
