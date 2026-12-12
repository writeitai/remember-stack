#!/usr/bin/env bash
# Run one pytest-split shard of an integration pack and keep its timings in
# $RUNNER_TEMP/durations.json. Usage: run-shard.sh SHARD SHARDS PATH...
set -euo pipefail
shard=$1
shards=$2
shift 2
durations="${RUNNER_TEMP:?}/durations.json"
cp .github/ci/integration-durations.json "$durations"
status=0
uv run pytest "$@" -q --tb=short --splits "$shards" --group "$shard" \
  --durations-path "$durations" --store-durations --clean-durations || status=$?
# The duration split can leave a trailing shard without tests, which pytest
# reports as exit 5. Shard 1 always gets tests first, so a pack that collects
# nothing still fails there.
if [[ "$status" == 5 && "$shard" != 1 ]]; then
  echo "Shard $shard of $shards has no tests; refresh the durations file."
  status=0
fi
exit "$status"
