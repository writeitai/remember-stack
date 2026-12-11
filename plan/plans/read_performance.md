# Read performance — delivery order

Build order for D180 ([read performance design](../designs/read_performance_design.md)).
The design describes the system; this file says what to build first and why.

**Status.** Design accepted 2026-12-11. Nothing below is implemented yet.

## Step 1 — the measurement setup

Build what the growth test needs before fixing anything, so every fix is
measured against the same baseline.

1. The catalog in `src/rememberstack/spine/query_space/workload/`: engine
   entries for the four assured operations and every runnable read on the
   docs site (guides and CLI, SDK and query-space references; rejection and
   wrong-answer examples excluded), the loader and its validation (every role known, every
   `next_page_of` resolves, every SQL entry passes the sandbox gate).
2. UMC's export of its console statements and the engine's copy
   (`umc_console.json`), plus the UMC CI check of design §7.3 (a UMC pull
   request). The suite A registry grows to the coverage design §7.1
   defines, and the export takes exactly those cases.
3. The deterministic generator in `benchmarks/read_growth/`, with the checked-in
   expected row counts and checksums for 1,000, 10,000 and 100,000 documents.
4. The harness: outcome checks, the work run through `pg_stat_statements`
   with its benchmark limits profile, `auto_explain` plans, the latency run,
   the JSON report and the Markdown summary.
5. CI, runnable but not yet blocking: the pull-request job (selected by a
   new `changed-scope.sh` output, not yet part of the `PR gate`), the nightly
   reference job, and a manual run of either. Measure both jobs' disk, memory
   and time on GitHub-hosted runners and record them in the design; shrink
   the pull-request pair if it does not fit the ten-minute target.
6. The public docs: supported read patterns are the catalog; other SQL,
   including console filter combinations, is best effort under the
   documented limits. Examples that fail the growth test are not rewritten
   here; the baseline lists them (step 2) and step 3 fixes them.

## Step 2 — baseline and tickets

Run both pairs on `main`. For every failing pattern, file one Board
ticket in project `remember` with the pattern ID, the work at both sizes (or
"work above the cap" for a pattern that timed out), the p95 (or "over the
deadline"), a first-principles diagnosis and the suspected remedy (query
shape or index, or a stored value at write time). Link T2 `c096c716`, T3
`c62a80c2` and T4 `7af9a852` instead of duplicating them. Record each
failure in `known_violations.json` with its ticket, pairs and gates, so the
gate starts green. Fixture and infrastructure faults are fixed, never
listed. Later additions follow design §8.5 (owner approval).

Then turn the gates on: the pull-request job becomes a hard lane of the
`PR gate` (`design/operations/pr-ci-fast-gate.md` gains the lane), and the
release workflow's publish jobs gain the reference-run dependency keyed to
`source_sha`.

## Step 3 — fixes

Fix the ticketed defects. A fix removes from `known_violations.json` the
pairs and gates it makes pass (design §8.5); a rule 0 defect that was
tracked only by its ticket closes with the ticket. Documented examples
are among them: the SQL guide's deployment-ID probes
(`SELECT count(*) FROM documents_live`) become bounded one-row reads; the
examples that aggregate the whole deployment (facts grouped by predicate,
facts whose newest testimony disagrees, the open query space design's RIGHT
query) are rewritten to a bounded scope, in the docs, `describe_query_space`'s
worked examples and the open query space design together, each bounding
evidence selection and ranking before its final limit; the full audit trail
pages one fact's evidence; the shipped `examples.claims_as_of` stops counting
unknown-precision claims across the whole deployment at read time, keeping
D41's exact `unknown_precision_excluded` meaning through a stored count; `GET /forgets` gains a
page (archive and forget design §3.5). These are rule 0 defects: each has
a ticket and stays on this delivery list even if it passes the gates
numerically; `known_violations.json` records only the pairs and gates a
pattern actually fails. The first stored value
also brings the reconciliation task of design §5.2. Each stored value's view
switch follows design §5.2's upgrade rule: with the trigger in the same
release, or, for application-side maintenance, in the next release, whose
migration reruns the backfill as a catch-up before switching the view. The
stored survivor mapping for the per-row merge walk ([D181](../designs/entity_survivor_mapping_design.md),
finishing draft PR #820 under rule 0 rather than its measured-miss trigger)
belongs here and brings that task: the `reconcile_stored_values` stage. Console statements that
aggregate across the deployment themselves (the observation and entity
sorts) follow design §7.4: the engine exposes the stored value, then UMC
changes the statement.

## Step 4 — production backstop

The engine's hourly per-deployment, per-group counters and its
`read_pattern_over_budget` error (design §9), saved-query timing at the
facade and other HTTP read timing per route,
and UMC's change to send the group name in its metadata-detail error reports.
This needs the catalog of step 1 and is independent of the fixes.
