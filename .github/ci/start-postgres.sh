#!/usr/bin/env bash
set -euo pipefail

# shellcheck source=.github/ci/docker-scope.sh
source "$(dirname "${BASH_SOURCE[0]}")/docker-scope.sh"
env_file="${GITHUB_ENV:-${RS_DOCKER_ENV_FILE:?Set RS_DOCKER_ENV_FILE for local testing}}"
container_name="${RS_DOCKER_JOB}-postgres"

# PostgreSQL 18 is the sole server baseline (D157). POSTGRES_IMAGE may select
# a released PG18 foundation instead of building this checkout's Dockerfile.
if [ -n "${POSTGRES_IMAGE:-}" ]; then
  image_name="${POSTGRES_IMAGE}"
  docker pull "${image_name}"
else
  image_name="${RS_DOCKER_JOB}:postgres"
  docker build --file Dockerfile.postgres --tag "${image_name}" .
fi
# RS_POSTGRES_DATA_DIR keeps the data on a chosen host directory instead of a
# Docker volume, so a large fixture can use the runner's largest disk.
if [[ -n "${RS_POSTGRES_DATA_DIR:-}" ]]; then
  storage="type=bind,source=${RS_POSTGRES_DATA_DIR},target=/var/lib/postgresql"
else
  docker volume create "${rs_docker_labels[@]}" "$container_name" >/dev/null
  storage="type=volume,source=$container_name,target=/var/lib/postgresql"
fi
# RS_POSTGRES_EXTRA_PRELOAD adds libraries, such as the read-growth jobs'
# pg_stat_statements and auto_explain, to the engine's own.
preload="pg_textsearch,pg_partman_bgw${RS_POSTGRES_EXTRA_PRELOAD:+,${RS_POSTGRES_EXTRA_PRELOAD}}"
# RS_POSTGRES_SHM_SIZE raises Docker's 64 MB /dev/shm, which parallel query
# workers outgrow on the read-growth fixtures.
shm=()
if [[ -n "${RS_POSTGRES_SHM_SIZE:-}" ]]; then
  shm=(--shm-size "$RS_POSTGRES_SHM_SIZE")
fi
network=(--network bridge)
if [[ -n "${RS_CI_NETWORK:-}" ]]; then
  network=(--network "$RS_CI_NETWORK" --network-alias postgres)
fi
docker run --detach --name "$container_name" "${rs_docker_labels[@]}" "${network[@]}" \
  --mount "$storage" ${shm[@]+"${shm[@]}"} \
  --env POSTGRES_USER=rememberstack \
  --env POSTGRES_PASSWORD=rememberstack_test \
  --env POSTGRES_DB=rememberstack_test \
  --publish 127.0.0.1::5432 \
  "${image_name}" \
  postgres \
  -c "shared_preload_libraries=${preload}" \
  -c pg_partman_bgw.dbname=rememberstack_test \
  -c pg_partman_bgw.role=rememberstack \
  -c max_prepared_transactions=2

for _ in {1..60}; do
  if docker exec --env PGPASSWORD=rememberstack_test "${container_name}" \
    psql --host 127.0.0.1 --username rememberstack --dbname rememberstack_test \
      --tuples-only --command 'SELECT 1' >/dev/null 2>&1; then
    endpoint="$(docker port "$container_name" 5432/tcp)"
    {
      echo "REMEMBERSTACK_DATABASE_URL=postgresql+psycopg://rememberstack:rememberstack_test@${endpoint}/rememberstack_test"
      echo "REMEMBERSTACK_TEST_PG_DUMP=docker exec ${container_name} pg_dump -U rememberstack -d rememberstack_test"
    } >> "$env_file"
    exit 0
  fi
  sleep 1
done

docker logs "${container_name}"
exit 1
