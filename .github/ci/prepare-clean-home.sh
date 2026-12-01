#!/usr/bin/env bash
# Provision an empty home for installer and Docker qualification.
set -euo pipefail
job_home="$(mktemp -d "$RUNNER_TEMP/remember-ci-home.XXXXXXXX")"
{
  echo "HOME=$job_home"
  echo "XDG_CACHE_HOME=$job_home/.cache"
  echo "XDG_CONFIG_HOME=$job_home/.config"
  echo "XDG_DATA_HOME=$job_home/.local/share"
} >> "$GITHUB_ENV"
