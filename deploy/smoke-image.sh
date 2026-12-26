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
fixture=$(mktemp -d "$root/.alexandria-image-smoke.XXXXXX")
cleanup() {
    local code=$?
    trap - EXIT
    if [[ "$code" != 0 ]]; then
        docker logs "$backend" --tail 35 >&2 || true
    fi
    docker stop --time 10 "$backend" "$postgres" >/dev/null 2>&1 || true
    docker container rm --volumes "$backend" "$postgres" >/dev/null 2>&1 || true
    docker network rm "$network" >/dev/null 2>&1 || true
    unlink "$fixture/settings"
    rmdir "$fixture"
    exit "$code"
}
trap cleanup EXIT

vector_enabled=${ALEXANDRIA_SMOKE_VECTOR_ENABLED:-false}
model_cache_dir=${ALEXANDRIA_SMOKE_MODEL_CACHE_DIR:-}
{
    printf 'set -a\n'
    for module in app vault mcp memory; do
        cat "$root/module_setting_envs/${module}_settings.env.example"
    done
    cat <<SETTINGS
DATABASE_URL=postgresql://postgres:smoke-only@postgres:5432/alexandria
SERVICE_RAG_VECTOR_ENABLED=${vector_enabled}
SERVICE_OBSIDIAN_VAULT_PATH=/tmp/vault
SERVICE_APP_VERSION=0.0.0
SERVICE_RUNTIME_REVISION=prior-secret-revision
SERVICE_RUNTIME_BUILD_TIMESTAMP=prior-secret-timestamp
set +a
SETTINGS
} > "$fixture/settings"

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

start_app() {
    local -a mounts=(
        --mount "type=bind,source=$fixture/settings,target=/run/secrets/settings,readonly"
    )
    if [[ -n "$model_cache_dir" ]]; then
        mounts+=(--mount "type=bind,source=$model_cache_dir,target=/app/.fastembed_cache,readonly")
    fi
    # Mirror backend/Dockerfile CMD directly; the internal network has no egress
    # so vector-enabled smoke runs must supply ALEXANDRIA_SMOKE_MODEL_CACHE_DIR.
    docker run -d --pull=never --name "$1" --network "$network" \
        "${mounts[@]}" \
        --entrypoint /bin/sh "$image" -ec '
            set -a
            . /run/secrets/settings
            set +a
            mkdir -p /tmp/vault
            /app/.venv/bin/alembic upgrade head
            exec /app/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
        ' >/dev/null
}
start_app "$backend"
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
docker exec "$backend" /bin/sh -ec 'tr "\000" "\n" </proc/1/environ' |
    jq -Rse --arg version "$version" --arg revision "$revision" --arg timestamp "$timestamp" '
        split("\n") | index("SERVICE_APP_VERSION=" + $version) != null and
        index("SERVICE_RUNTIME_REVISION=" + $revision) != null and
        index("SERVICE_RUNTIME_BUILD_TIMESTAMP=" + $timestamp) != null' >/dev/null

job_id=$(docker exec "$backend" curl -fsS --max-time 10 \
    -H 'content-type: application/json' \
    -d '{"requested_by":"container-smoke","source_id":"image-smoke","limit":1}' \
    http://127.0.0.1:8000/operations/maintenance/embedding-reindex/jobs | jq -er '.job_id')

for attempt in {1..45}; do
    job=$(docker exec "$backend" curl -fsS --max-time 10 \
        "http://127.0.0.1:8000/operations/maintenance/jobs/$job_id")
    case "$(jq -er '.status' <<<"$job")" in
        SUCCEEDED)
            printf 'Alexandria %s backend, PostgreSQL, release provenance and in-process job consumer verified.\n' "$version"
            exit 0
            ;;
        FAILED|DEAD_LETTER)
            printf 'The smoke maintenance job failed: %s\n' "$job" >&2
            exit 1
            ;;
    esac
    sleep 2
done
printf 'The integrated backend did not finish its smoke maintenance job.\n' >&2
exit 1
