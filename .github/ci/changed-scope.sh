#!/usr/bin/env bash
# Classify the exact tree checked by a PR run. Only explicit false lets a job skip.
set -euo pipefail

flags=(python workers surfaces adapters compose arm64 compatibility typescript website examples)
for flag in "${flags[@]}"; do printf -v "$flag" false; done

need() {
  local flag
  for flag in "$@"; do printf -v "$flag" true; done
}

emit() {
  local flag
  for flag in "${flags[@]}"; do
    printf '%s=%s\n' "$flag" "${!flag}"
  done | tee -a "${GITHUB_OUTPUT:?}"
}

run_all() {
  echo "$1; running all checks"
  need "${flags[@]}"
  emit
  exit 0
}

[[ "${GITHUB_EVENT_NAME:-}" == pull_request ]] || run_all "Full run for ${GITHUB_EVENT_NAME:-unknown event}"

# The workflow checks out GitHub's PR merge commit with both parents. Require
# its parents to match the event before trusting the tree comparison.
base=${BASE_SHA:-}
head=${HEAD_SHA:-}
if [[ -z "$base" || -z "$head" || "$(git rev-parse --verify HEAD^1 2>/dev/null)" != "$base" ||
  "$(git rev-parse --verify HEAD^2 2>/dev/null)" != "$head" ]]; then
  run_all "PR base or head is missing or does not match the checked-out merge commit"
fi

# Preserve both paths when code is moved into a docs directory. Use NUL
# delimiters so spaces, newlines and Git's path quoting can't hide a change.
paths=$(mktemp)
trap 'rm -f -- "$paths"' EXIT
if ! git diff --no-renames --name-only -z "$base" HEAD -- > "$paths"; then
  run_all "Cannot diff against PR base"
fi

while IFS= read -r -d '' path; do
  case "$path" in
    # CI control includes every workflow, action, compose file and helper.
    .github/*) run_all "CI control changed: $path" ;;
    # This Markdown is read by an integration test.
    plan/designs/open_query_space_design.md) need surfaces ;;
    # Internal prose only. Website MDX is a build/test input and package
    # metadata reads README.md, so neither belongs in this list.
    AGENTS.md | CLAUDE.md | decisions.md | .agents/*.md | design/*.md | docs/development/*.md | plan/*.md)
      ;;
    website/* | scripts/check_docs_truth.py | scripts/check_docs_seo.py | scripts/generate_docs_llms.py)
      need website
      case "$path" in
        # Unit tests enforce constraints on the public MDX.
        website/src/app/docs/*.mdx) need python ;;
      esac
      case "$path" in
        website/src/app/docs/start/quickstart/page.mdx | website/src/app/docs/start/connect-your-agent/page.mdx \
          | website/src/app/docs/reference/cli/page.mdx | website/src/app/docs/reference/python-sdk/page.mdx \
          | website/src/app/docs/reference/mcp/page.mdx) need compose ;;
        website/src/app/docs/reference/query-space/page.mdx) need surfaces ;;
      esac
      ;;
    packages/typescript-client/*)
      need compatibility typescript
      case "$path" in
        packages/typescript-client/contracts/schemas.json) need website ;;
        # The Python SDK, CLI and MCP tests also read this fixture.
        packages/typescript-client/tests/fixtures/object-store-outage.json) need python ;;
      esac
      ;;
    Dockerfile | Dockerfile.postgres | .dockerignore | compose.yaml | .env.example | docker/*)
      need python compose arm64 compatibility
      case "$path" in
        compose.yaml | .env.example) need adapters ;;
      esac
      ;;
    benchmarks/capabilities/*)
      need python examples
      ;;
    examples/*)
      need examples
      ;;
    src/remember/* | src/rememberstack/* | src/tests/* | benchmarks/*)
      need python
      case "$path" in
        src/remember/* | src/rememberstack/*) need compatibility typescript ;;
      esac
      case "$path" in
        src/remember/* | src/rememberstack/core/* | src/rememberstack/model/* | src/rememberstack/ports/* \
          | src/rememberstack/spine/* | src/rememberstack/profiles/* | src/rememberstack/llm/* \
          | src/rememberstack/workers/base.py | src/tests/fixtures/*)
          need workers surfaces adapters ;;
        # Compose mounts the same reset helper that the integration suites use.
        src/tests/database_reset.py) need workers surfaces adapters compose ;;
        src/rememberstack/workers/* | src/tests/workers/* | src/tests/spine/* | benchmarks/d162_replay.py)
          need workers ;;
        src/rememberstack/surfaces/* | src/rememberstack/eval/* \
          | src/tests/surfaces/* | src/tests/eval/*)
          need surfaces ;;
        src/rememberstack/adapters/* | src/tests/adapters/* | src/tests/profiles/* | src/tests/spikes/*)
          need adapters ;;
        # Top-level Python helpers and conftest are shared across suites.
        src/tests/*/*) ;;
        src/tests/*.py) need workers surfaces adapters ;;
      esac
      case "$path" in
        src/rememberstack/profiles/* | src/rememberstack/adapters/selfhost/*) need compose arm64 ;;
      esac
      ;;
    *) run_all "Unclassified path: $path" ;;
  esac
done < "$paths"

emit
