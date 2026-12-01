#!/usr/bin/env bash
# Remove only this job's containers, volumes, networks and locally built tags.
set -euo pipefail
# shellcheck source=.github/ci/docker-scope.sh
source "$(dirname "${BASH_SOURCE[0]}")/docker-scope.sh"
filters=(--filter "label=gha-runner=${RUNNER_NAME}" --filter "label=gha-job=${RS_DOCKER_JOB}")
status=0
docker ps -aq "${filters[@]}" | xargs -r docker rm -fv || status=1
docker volume ls -q "${filters[@]}" | xargs -r docker volume rm || status=1
docker network ls -q "${filters[@]}" | xargs -r docker network rm || status=1
docker image ls --format '{{.Repository}}:{{.Tag}}' --filter "reference=${RS_DOCKER_JOB}:*" \
  | xargs -r docker image rm || status=1
exit "$status"
