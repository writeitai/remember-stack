# Read performance — delivery order

Build order for D180 ([read performance design](../designs/read_performance_design.md)).
The design describes the system; this file says what to build first and why.

**Status.** Design accepted 2026-12-11. Nothing below is implemented yet.

## Step 1 — the measurement setup

Build what the growth test needs before fixing anything, so every fix is
measured against the same baseline.

1. The catalog in `src/rememberstack/spine/query_space/workload/`: engine
   entries for the four assured operations and the documented examples, the
   loader and its validation (every role known, every `next_page_of` resolves,
   every SQL entry passes the sandbox gate).
2. UMC's export of its console statements and the engine's copy
   (`umc_console.json`), plus the UMC CI check of design §7.3 (a UMC pull
   request).
3. The deterministic generator in `benchmarks/read_growth/`, with the checked-in
   expected row counts and checksums for 1,000, 10,000 and 100,000 documents.
4. The harness: work through `pg_stat_statements`, time samples, plans, the
   JSON report and the Markdown summary.
5. CI: the pull-request job (selected by read-affecting paths), the nightly
   reference job and the release gate. Measure the reference job's disk,
   memory and time on a GitHub-hosted runner and record them in the design.
6. The public docs: supported read patterns are the catalog; other SQL is best
   effort under the documented limits.

## Step 2 — baseline and tickets

Run the reference pair on `main`. For every failing pattern, file one Board
ticket in project `remember` with the pattern ID, the work at both sizes, the
p95, a first-principles diagnosis and the suspected remedy (query shape or
index, or a stored value at write time). Link T2 `c096c716`, T3 `c62a80c2`
and T4 `7af9a852` instead of duplicating them. Record each failure in
`known_violations.json` with its ticket, so the gate starts green and only
shrinks.

## Step 3 — fixes

Fix the listed violations, each removing its entry. The first stored value
also brings the reconciliation task of design §5.2. Finishing draft PR #820
(a stored survivor mapping for the per-row merge walk) belongs here, under
rule 0 rather than its measured-miss trigger.

## Step 4 — production backstop

The engine's hourly per-pattern p95 and its `read_pattern_over_budget` error
(design §9), and UMC's forwarding of that code through its error reports.
This needs the catalog of step 1 and is independent of the fixes.
