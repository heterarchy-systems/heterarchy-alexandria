#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 ]]; then
    printf 'Usage: %s IMAGE VERSION\n' "$0" >&2
    exit 2
fi
image=$1
version=$2
root=$(cd "$(dirname "$0")/.." && pwd)
base=alexandria-image-smoke-$$
network=$base
backend=$base-backend
postgres=$base-postgres
cleanup() {
    local code=$?
    trap - EXIT
    if [[ "$code" != 0 ]]; then
        docker logs "$backend" --tail 35 >&2 || true
    fi
    docker stop --time 10 "$backend" "$postgres" >/dev/null 2>&1 || true
    docker container rm --volumes "$backend" "$postgres" >/dev/null 2>&1 || true
    docker network rm "$network" >/dev/null 2>&1 || true
    exit "$code"
}
trap cleanup EXIT

vector_enabled=${ALEXANDRIA_SMOKE_VECTOR_ENABLED:-false}
model_cache_dir=${ALEXANDRIA_SMOKE_MODEL_CACHE_DIR:-}
mounts=()
for module in app vault mcp memory; do
    file="${module}_settings.env"
    mounts+=(--mount "type=bind,source=$root/module_setting_envs/$file.example,target=/module_setting_envs/$file,readonly")
done
if [[ -n "$model_cache_dir" ]]; then
    mounts+=(--mount "type=bind,source=$model_cache_dir,target=/app/.fastembed_cache,readonly")
fi

docker network create --internal "$network" >/dev/null
docker run -d --name "$postgres" --network "$network" --network-alias postgres \
    -e POSTGRES_DB=alexandria -e POSTGRES_PASSWORD=smoke-only \
    "${ALEXANDRIA_SMOKE_POSTGRES_IMAGE:-pgvector/pgvector:pg17}" >/dev/null
db_ready=false
for attempt in {1..30}; do
    if docker exec "$postgres" pg_isready -U postgres -d alexandria -h 127.0.0.1 >/dev/null 2>&1; then
        db_ready=true
        break
    fi
    sleep 2
done
[[ "$db_ready" == true ]]

# Exercise the image CMD with file settings, as in Compose. Never source them as shell code.
docker run -d --pull=never --name "$backend" --network "$network" \
    "${mounts[@]}" --tmpfs /tmp/vault \
    -e DATABASE_URL=postgresql://postgres:smoke-only@postgres:5432/alexandria \
    -e SERVICE_RAG_VECTOR_ENABLED="$vector_enabled" \
    -e SERVICE_OBSIDIAN_VAULT_PATH=/tmp/vault \
    "$image" >/dev/null
app_ready=false
for attempt in {1..40}; do
    if docker exec "$backend" curl -fsS --max-time 3 http://127.0.0.1:8000/health/ready 2>/dev/null |
        jq -e '.status == "ok" and .checks.app == "ok" and .checks.database == "ok"' >/dev/null; then
        app_ready=true
        break
    fi
    [[ "$(docker inspect --format '{{.State.Running}}' "$backend")" == true ]] || break
    sleep 2
done
[[ "$app_ready" == true ]]

revision=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")
timestamp=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.created"}}' "$image")
docker exec -i "$backend" /app/.venv/bin/python - "$version" "$revision" "$timestamp" <<'PY'
import sys
from importlib.metadata import version

from app.platform.config.app_config import AppConfig

settings = AppConfig()
assert version("heterarchy-alexandria") == sys.argv[1]
assert settings.runtime_revision == sys.argv[2]
assert settings.runtime_build_timestamp == sys.argv[3]
PY

job_id=$(docker exec "$backend" curl -fsS --max-time 10 \
    -H 'content-type: application/json' \
    -d '{"requested_by":"container-smoke","source_id":"image-smoke","limit":1}' \
    http://127.0.0.1:8000/operations/maintenance/embedding-reindex/jobs | jq -er '.job_id')

request=$(jq -cn --arg id "$job_id" '{job_ids: [$id]}')
for attempt in {1..45}; do
    status=$(docker exec "$backend" curl -fsS --max-time 10 \
        -H 'content-type: application/json' -d "$request" \
        http://127.0.0.1:8000/operations/maintenance/jobs/batch-status |
        jq -er --arg id "$job_id" '.jobs[] | select(.job_id == $id) | .status')
    case "$status" in
        SUCCEEDED)
            printf 'Alexandria %s backend, PostgreSQL, release provenance and in-process job consumer verified.\n' "$version"
            exit 0
            ;;
        FAILED|DEAD_LETTER)
            printf 'The smoke maintenance job failed: %s\n' "$status" >&2
            exit 1
            ;;
    esac
    sleep 2
done
printf 'The integrated backend did not finish its smoke maintenance job.\n' >&2
exit 1
