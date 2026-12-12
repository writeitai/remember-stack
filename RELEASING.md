# Releasing RememberStack

The `Release` workflow publishes one version to PyPI and GHCR, then creates a GitHub release
containing the Python distributions, the same version-pinned `compose.yaml`, the generated
`openapi.json`, and the example environment as `default.env.example` (GitHub's public asset
name for the source `.env.example`). It accepts only tags exactly matching
`vMAJOR.MINOR.PATCH`.

## One-time owner setup

The one-time owner setup is complete:

1. D77 records explicit acceptance of the preliminary naming risk. `CLA.md`, the trademark policy,
   pull-request template, and metadata-only `CLA` workflow are present. The emitted `CLA` status is
   a required `main` check with administrator enforcement. Since 2026-12-02 GitHub blocks
   `pull_request_target` in public repositories by default, so repository Actions policy 19555
   ("Allow pull_request_target for the CLA workflow (D77)", enforcement `active`) allows only the
   `pull_request_target` event for `.github/workflows/cla.yml`. Without it the workflow ends in
   `startup_failure` and every pull request is blocked. Recreate it with:

   ```bash
   gh api -X POST -H "X-GitHub-Api-Version: 2026-03-10" \
     repos/writeitai/remember-stack/actions/policies --input - <<'JSON'
   {"name": "Allow pull_request_target for the CLA workflow (D77)", "enforcement": "active",
    "conditions": {"workflow_path": {"include": [".github/workflows/cla.yml"], "exclude": []}},
    "rules": [{"type": "restrict_action_events",
               "parameters": {"allowed_events": ["pull_request_target"]}}]}
   JSON
   ```

   Check it with `gh api repos/writeitai/remember-stack/actions/policies`.
2. The GitHub repository is `writeitai/remember-stack`. Update each existing clone if needed:

   ```bash
   git remote set-url origin git@github.com:writeitai/remember-stack.git
   ```

   Under D108, the canonical PyPI distribution is `remember` (providing the `remember` CLI launcher
   and the `remember` Python client package),
   published from this repository starting with `v0.17.0`. The container image package is `ghcr.io/writeitai/remember-stack`.
3. The GitHub environment `pypi` scopes the PyPI trusted publisher. It has no required
   reviewer: merging the reviewed release pull request is the only approval.
4. The PyPI account uses two-factor authentication and has an active
   [Trusted Publisher](https://docs.pypi.org/trusted-publishers/)
   with these exact values:

   | Field | Value |
   |---|---|
   | PyPI project name | `remember` |
   | GitHub owner | `writeitai` |
   | Repository | `remember-stack` |
   | Workflow | `release.yml` |
   | Environment | `pypi` |

   This publisher replaced the retired `writeitai/ultimate-memory-cloud` / `release-remember.yml`
   / `pypi-remember` publisher after the `0.17.0` upload succeeded. Do not restore a second
   publisher for the same package.
5. The active `Protect release tags` ruleset restricts creation, update, and deletion of tags
   matching `v*` to repository administrators. The workflow token cannot create these tags.

No PyPI password or long-lived API token belongs in GitHub secrets. The workflow requests a
short-lived OpenID Connect credential for the PyPI job. The jobs that prepare
a release PR, create the GitHub release, and notify UMC use their own
Google Workload Identity Federation trust. It accepts those workflows only
from `main` in the `production` environment and lets them read the release
App key from the `remember-stack` Secret Manager project. See the [GitHub App
operations runbook](https://github.com/writeitai/ultimate-memory-cloud/blob/main/docs/operations/github-app-bootstrap.md).

## Cutting a release

Prepare a normal pull request that updates both `project.version` in `pyproject.toml` and the
GHCR tag in `compose.yaml`. After each release, the `Prepare next release` workflow opens a "Prepare vX.Y.Z" pull request
for the next patch once main has new commits. It runs `scripts/prepare_next_release.py` and
regenerates the lockfile, `openapi.json`, the llms files and the TypeScript client exports. It
never merges: start your release branch from it, add the changelog and the steps below, and
close it. Update release-facing documentation in the same pull request. The
contract check rejects drift:

```bash
uv run python scripts/check_release_contract.py --tag v0.17.0
```

That release pull request also refreshes the PostgreSQL foundation pins in
`Dockerfile.postgres`: use the reviewed official PostgreSQL 18.x base digest (minor and image at
least two weeks old),
pin the intended PGDG pgvector and pg_partman package versions, and pin the
pg_textsearch source revision plus source, license, and
notice checksums. Build the Dockerfile for both architectures, record each
embedded artifact manifest and immutable image digest, and run the extension
and graph release matrix before tagging. The tag workflow then rebuilds and
publishes `ghcr.io/writeitai/remember-stack-postgres:18-VERSION` for both
architectures, each built on a native runner (the pg_textsearch worker-count
regression has failed under QEMU emulation), and attaches `postgres-image-digests.json` to the GitHub release;
UMC consumes the recorded manifest digest, never that human-readable tag.
Updating the foundation pins remains a manual, reviewable patch cadence;
publishing and digest capture are mechanical and mutable database-image tags
are not used.

After that pull request is merged and `main` is green, tag its exact merge commit:

```bash
git switch main
git pull --ff-only
git tag -a v0.17.0 -m "Remember 0.17.0"
git push origin v0.17.0
```

An administrator must push the tag at the exact verified source commit before
the GitHub-release job runs. A `main` push may start the workflow before the
tag exists; if the job then fails with the tag-creation rule, create the
annotated tag at that immutable source SHA and rerun only the failed jobs.
Never move an existing release tag.

The workflow validates the tag, builds the wheel and source distribution, and
waits for CI to pass on the release commit instead of running the suite again.
It then publishes `remember==0.17.0` plus
`ghcr.io/writeitai/remember-stack:0.17.0` and the PostgreSQL foundation, both
for linux/amd64 and linux/arm64. It creates the GitHub release only after both
registries accept their artifacts and both image manifests prove amd64 plus
arm64 digests.

PyPI and GHCR do not support an atomic cross-registry transaction. Never reuse a published
version after a partial failure: fix the cause, complete the missing publish when safe, or cut the
next patch version.

## TypeScript client on npm

`@rememberdev/client` (`packages/typescript-client`) has its own version, independent of the
engine's (D141). It reaches npm with no human step (D178, D179):

- The `Prepare next release` workflow also takes the next SDK patch version, because every
  release changes the engine version the SDK's CLI runs (`uvx remember==VERSION` for `setup`,
  `doctor` and `mcp`). Start the release branch from that pull request so it carries the SDK
  version; a release without it leaves npm on the previous SDK.
- A push to `main` that changes `packages/typescript-client/package.json` starts
  `typescript-client-publish.yml`. Only that push run publishes, and only when the push changed
  the package's `version`. It publishes only a version npm does not have, only once PyPI has the
  engine version the CLI runs, and only after the `TypeScript client` workflow passes on the same
  commit. It then packs the tarball and publishes it with provenance, so the checked commit,
  the tarball and the provenance name one commit. npm makes it the `latest` version, unless
  `main` already carries a higher SDK version. In that case it publishes under the `superseded`
  dist-tag, for example when an SDK-only version merged during the release hour reaches npm
  first. The job reads `main`'s version from Git inside the publish queue, not from npm's
  cached metadata. Waiting publishes queue in order, none replaces another, and each holds the
  queue until npm serves its version.
- At a release merge, PyPI does not have the engine version yet, so the push run publishes
  nothing. The `release-completed` event this release workflow sends at its end carries the
  released commit (`source_sha`). The publish workflow then re-runs that commit's push run, which
  keeps its original commit even when `main` has moved on. A release therefore reaches npm
  about an hour after its pull request merges, once PyPI has it.
- To retry a failed publish, re-run the push run for the release merge commit:
  `gh run list --workflow typescript-client-publish.yml --event push --commit <merge SHA>`,
  then `gh run rerun <run ID>`. It skips a version npm already has. Never reuse a published
  version: fix the cause and raise the patch version.

The npm package trusts one publisher, and no npm token belongs in GitHub:

| Field | Value |
|---|---|
| Publisher | GitHub Actions |
| Organization or user | `writeitai` |
| Repository | `remember-stack` |
| Workflow filename | `typescript-client-publish.yml` |
| Environment name | `npm-publish` |
| Allowed actions | `npm publish` (npm always allows `npm stage publish`) |

The package's publishing access is "Require two-factor authentication and disallow bypass 2fa
tokens", which trusted publishing is not affected by. The `npm-publish` GitHub environment
accepts only `main` and holds no secrets. Renaming the workflow or the
environment breaks publishing until the npm package's trusted publisher is updated, which
needs the npm account holder's 2FA. `0.1.0` was the one release made with a token: CI staged
it on 2026-12-08, the owner approved it with 2FA on 2026-12-10, and the token was revoked. It
is on the `bootstrap` dist-tag; npm's `latest` moves to the first version the workflow
publishes.

## `0.17.0` cutover record (2026-09-23)

- Source commit: `78fee141484729be3763fe886c4d7cff595c09e7` (PR #446).
  The owner-created annotated `v0.17.0` tag resolves to that commit.
- [Release run 35788878236](https://github.com/writeitai/remember-stack/actions/runs/35788878236)
  completed on attempt 3. Attempt 1 exposed the missing `remember` PyPI
  trusted publisher; attempt 2 published both Python distributions but the
  workflow token could not create the administrator-protected tag. The owner
  added the publisher and tag, then resumed the same release.
- PyPI has [`remember==0.17.0`](https://pypi.org/project/remember/0.17.0/)
  wheel and source archive. The one-time
  [`rememberstack==0.17.0`](https://pypi.org/project/rememberstack/0.17.0/)
  forwarder was also published, then the `rememberstack` project was archived
  rather than deleted. Its 24 releases and existing pins remain available;
  new uploads are blocked and PyPI search no longer promotes the name.
- The [GitHub release](https://github.com/writeitai/remember-stack/releases/tag/v0.17.0)
  is titled `remember 0.17.0` and attaches only canonical `remember` Python
  files alongside deployment inputs and image receipts. Application image:
  `sha256:df9ca49f6249b8a848f429a1688324467615ce7818de37dfc19e8c589678b587`.
  PostgreSQL multi-architecture manifest:
  `sha256:59ed1414da1f5f366b7e1c5f0f6028a9bc99a15183debbd6d52d3b4a94062684`
  (amd64 and arm64 receipts attached).
- The PyPI `remember` project now lists only this repository's `release.yml`
  / `pypi` trusted publisher. No long-lived publishing token was created.

## GHCR visibility

The `remember-stack` container package was made public after the `v0.1.0` image push, so later
versions in the same package support anonymous Compose pulls without another visibility step. A
new package namespace would default to private and require the same one-time review. GitHub warns
that a public package cannot be made private again.

The image carries standard OCI source labels generated from the repository metadata, which links
the package back to this repository. Docker Hub is intentionally not a second publication target.

## Verify the public artifacts

Run these checks from a clean machine or temporary directory:

```bash
uvx --from remember==0.17.0 remember --version
docker pull ghcr.io/writeitai/remember-stack:0.17.0
gh release download v0.17.0 --repo writeitai/remember-stack \
  --pattern compose.yaml --pattern default.env.example --pattern openapi.json
found=$(jq -r '.info.version' openapi.json) || {
  echo "cannot read openapi.json" >&2
  exit 1
}
[ "$found" = "0.17.0" ] || {
  echo "openapi.json is version $found, expected 0.17.0" >&2
  exit 1
}
cp default.env.example .env
docker compose --env-file .env up --no-build --pull always --detach --wait
curl --fail http://localhost:8000/healthz
docker compose --env-file .env down --volumes
```

The final command deletes the disposable verification deployment and its volumes.
