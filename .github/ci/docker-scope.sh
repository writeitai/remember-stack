#!/usr/bin/env bash
# Source before creating or removing Docker resources for tests.
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
  : "${RUNNER_NAME:?GitHub runner name is required}"
  : "${GITHUB_RUN_ID:?GitHub run ID is required}"
  : "${GITHUB_RUN_ATTEMPT:?GitHub run attempt is required}"
  : "${GITHUB_JOB:?GitHub job name is required}"
  export RS_DOCKER_JOB="rs-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}-${GITHUB_JOB}${RS_DOCKER_MATRIX:+-${RS_DOCKER_MATRIX}}"
else
  if [[ ! "${RS_DOCKER_JOB:-}" =~ ^rs-local-[a-z0-9-]+$ ]]; then
    echo 'Set RS_DOCKER_JOB to a unique rs-local-… name for local testing.' >&2
    return 2
  fi
  export RUNNER_NAME=local
fi

# shellcheck disable=SC2034 # Consumed by the caller.
rs_docker_labels=(--label "gha-runner=${RUNNER_NAME}" --label "gha-job=${RS_DOCKER_JOB}")
