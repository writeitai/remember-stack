#!/usr/bin/env bash
# Rebuild integration-durations.json from the shard timings of a few recent
# green CI runs (artifacts last 14 days), keeping each test's slowest time.
# Usage: .github/ci/refresh-durations.sh RUN_ID...
set -euo pipefail
(($# > 0)) || { echo "usage: $0 RUN_ID..." >&2; exit 2; }
downloads="$(mktemp -d)"
trap 'rm -rf -- "$downloads"' EXIT
for run in "$@"; do
  gh run download "$run" --repo writeitai/remember-stack \
    --pattern 'integration-durations-*' --dir "$downloads/$run"
done
# Ids longer than 300 characters embed generated file bytes; they are fast
# and would only bloat the file.
jq --sort-keys --slurp 'map(to_entries) | flatten | group_by(.key)
  | map({key: .[0].key, value: (map(.value) | max)}) | from_entries
  | with_entries(select(.key | length < 300))' \
  "$downloads"/*/*/durations.json > "$downloads/merged.json"
mv "$downloads/merged.json" "$(dirname "$0")/integration-durations.json"
