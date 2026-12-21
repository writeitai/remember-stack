# PR CI fast gate (target &lt;10 minutes)

Workflows: [CI](../../.github/workflows/ci.yml) and
[Nightly CI](../../.github/workflows/ci-nightly.yml).

## Problem

PR CI ran the full suite on Python 3.12/3.13/3.14 with coverage (~45–55 min
wall). Design-only and narrow code PRs paid the same cost. A flake on a
non-required matrix cell (3.14) skipped the required Coverage job and blocked
merge.

## Decision

| Lane | When | Contents | Required for merge |
| --- | --- | --- | --- |
| **PR gate** | every PR, push to main, or manual CI run | Requires the applicable Quality, Unit, Contract smoke, workers and spine integration, ARM64 image, and Examples and capabilities jobs to pass. | **Yes** (check name `PR gate`) |
| **Path integration** | PR when source paths match | Postgres integration suites, each pack split by recorded test duration across parallel shards. Workers and spine run as one pack, `Integration (workers and spine N)`, which the PR gate requires; the surfaces and adapters packs stay soft. | Workers and spine through `PR gate`; others no (soft; failures still visible) |
| **Compose quickstart** | PR when compose/Docker/selfhost paths match | existing compose cold-start gate | No |
| **Nightly CI** | schedule or manual Nightly CI run | full matrix 3.12–3.14, full `pytest src/tests --cov`, coverage report, compose quickstart | Release confidence |

CLA remains a separate required check. PR CI runs on Python 3.14, the engine
image's runtime; only Nightly CI covers 3.12 and 3.13.

## Path map

The [scope script](../../.github/ci/changed-scope.sh) is shared by CI, the
compatibility matrix, the TypeScript client and Docs Site. Each PR compares
GitHub's checked-out merge commit with its base. Rename detection is disabled
so moving a source file into an internal docs directory still counts as a
source deletion. The script lists internal prose paths eligible to skip
every build and test. Published MDX stays a site build input and some pages
also exercise client checks.

A job skips only when classification succeeds and returns an explicit
`false` for that job. Missing and mismatched PR revisions, unclassified
paths, changes anywhere under `.github/`, pushes to `main`, and manual
runs select all ordinary jobs. Shared engine and Python client modules select
all integration packs. Unit and integration inventory paths live under
`.github/ci/`.

Each PR supersedes its earlier check runs. Closing a same-repository PR also
cancels active checks tied to its exact head revision. Pushes to `main` and
manual runs have unique concurrency groups. Pages publishing serializes
separately and checks the current `main` revision once inside the queue.

## Explicit non-goals

- Fixing AGE INT128 / graph flakiness (tracked separately).
- Perfect path→test dependency analysis (would need import-graph tooling).
- Requiring coverage on every PR.

## Costs / risks

- A change that only breaks an unselected integration file can merge green and
  fail nightly. Mitigation: shared-core expansion, contract-smoke skeleton, and
  nightly alerts on `main`.
- Unit path list can drift; regenerate with the same heuristic when adding
  suites and keep contract-smoke intentionally small.

## Branch-protection cutover (required with this change)

Current required contexts (before): `checks (3.12)`, `checks (3.13)`,
`Coverage report`, `CLA`.

After this workflow lands on `main`, PRs no longer emit the old matrix or
Coverage contexts. Cutover procedure:

1. Open the PR that adds this workflow; do **not** remove old required contexts
   until `PR gate` has reported success at least once on that PR.
2. In branch protection / ruleset for `main`, **add** required check `PR gate`
   (display name; job `name: PR gate` in `ci.yml`). Keep `CLA`.
3. **Remove** required checks `checks (3.12)`, `checks (3.13)`, and
   `Coverage report` only after step 2 is saved.
4. Confirm a green PR can merge; confirm a red `PR gate` cannot.
5. Manually dispatch **Nightly CI** once on `main` after merge.
6. Rollback: restore the previous `ci.yml` matrix jobs that emit the old check
   names **before** re-adding those contexts to protection (otherwise merges
   wait forever).

Owner: repository admins performing the ruleset edit. Soft integration failures
do not block merge; nightly is the backstop (Actions failure visibility; formal
alerting is a follow-up).

## Follow-up

- pytest markers (`unit` / `pg` / `graph`) for finer control.
- Diff-cover on PR instead of full coverage.
- Nightly failure notification (issue / chat) with an owner SLA.
- Drop soft integration from PR once local pre-push is standard.
