#!/usr/bin/env bash
set -euo pipefail

repository=ghcr.io/heterarchy-systems/heterarchy-alexandria
backend=alexandria_alexandria-backend
worker=alexandria_alexandria-maintenance-worker
postgres=alexandria_alexandria-postgres
redis=alexandria_alexandria-redis
entrypoint=/usr/local/bin/alexandria-swarm-app
version=${1:-}
if [[ $# != 1 || ! "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
    printf 'Usage: %s MAJOR.MINOR.PATCH\n' "$0" >&2
    exit 2
fi

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

service_image() {
    docker service inspect --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}' "$1"
}

service_replicas() {
    docker service inspect --format '{{.Spec.Mode.Replicated.Replicas}}' "$1"
}

worker_service_exists() {
    docker service inspect "$worker" >/dev/null 2>&1
}

running_task() {
    docker ps --filter "label=com.docker.swarm.service.name=$1" --format '{{.ID}}'
}

task_image() {
    docker container inspect --format '{{.Image}}' "$1"
}

wait_for_task() {
    local service=$1 expected_image=$2 expected_state=$3 task state
    for attempt in {1..90}; do
        task=$(running_task "$service") || return 1
        if [[ "$task" =~ ^[a-f0-9]+$ ]] && [[ "$(task_image "$task")" == "$expected_image" ]]; then
            state=$(docker container inspect --format \
                '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$task")
            if [[ "$state" == "$expected_state" ]]; then
                return 0
            fi
        fi
        sleep 2
    done
    printf '%s did not become %s.\n' "$service" "$expected_state" >&2
    return 1
}

wait_for_worker_stop() {
    for attempt in {1..70}; do
        if [[ "$(service_replicas "$worker")" == 0 ]] && [[ -z "$(running_task "$worker")" ]]; then
            return 0
        fi
        sleep 2
    done
    printf 'The maintenance worker did not stop.\n' >&2
    return 1
}

require_no_pending_jobs() {
    local pending
    pending=$(curl --noproxy '*' --fail --silent --show-error --max-time 5 \
        http://127.0.0.1:8000/operations/maintenance/queue/status |
        jq -er '.pending')
    [[ "$pending" == 0 ]] ||
        fail "Maintenance queue has $pending active jobs. Drain the queue and retry."
}

wait_for_maintenance_consumer() {
    local redis_task
    for attempt in {1..45}; do
        redis_task=$(running_task "$redis") || return 1
        if [[ "$redis_task" =~ ^[a-f0-9]+$ ]] &&
            docker exec "$redis_task" redis-cli CLIENT LIST TYPE normal 2>/dev/null |
                awk '/cmd=xreadgroup([[:space:]]|$)/ { found=1 } END { exit !found }'; then
            return 0
        fi
        sleep 2
    done
    printf 'The backend maintenance consumer did not connect to Redis.\n' >&2
    return 1
}

maintenance_queue_enabled_for_task() {
    local task=$1
    docker exec -i "$task" /bin/sh -ec '. /run/secrets/settings; exec /app/.venv/bin/python -' <<'PY_CONFIG'
from importlib import import_module
from importlib.util import find_spec

legacy_module = "app.platform.config.maintenance_queue_config"
module = legacy_module if find_spec(legacy_module) else "app.platform.config.redis_config"
config = import_module(module).MaintenanceQueueConfig()
print("enabled" if config.queue_enabled else "disabled")
PY_CONFIG
}

maintenance_queue_enabled() {
    local backend_task
    backend_task=$(running_task "$backend") || return 1
    [[ "$backend_task" =~ ^[a-f0-9]+$ ]] || return 1
    maintenance_queue_enabled_for_task "$backend_task"
}

wait_for_update() {
    local service=$1 expected_state=$2 state
    for attempt in {1..90}; do
        state=$(docker service inspect --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' "$service") ||
            return 1
        [[ "$state" != "$expected_state" ]] || return 0
        case "$state" in
            paused|rollback_paused) break ;;
        esac
        sleep 2
    done
    printf 'Swarm update did not complete for %s (%s).\n' "$service" "$state" >&2
    return 1
}

verify_worker_stability() {
    local expected_image=$1 task
    wait_for_task "$worker" "$expected_image" running || return 1
    task=$(running_task "$worker") || return 1
    [[ "$task" =~ ^[a-f0-9]+$ && "$(task_image "$task")" == "$expected_image" ]] || return 1
    # Adding a task from zero replicas does not set Swarm UpdateStatus.
    for attempt in {1..8}; do
        sleep 2
        [[ "$(running_task "$worker")" == "$task" ]] || return 1
    done
}

ready() {
    curl --noproxy '*' --fail --silent --show-error --max-time 5 http://127.0.0.1:8000/health/ready |
        jq -e '.status == "ok" and .checks.app == "ok" and .checks.redis == "ok" and .checks.database == "ok"' >/dev/null
}

restore_previous_images() {
    local current_backend
    if worker_service_exists && [[ "$(service_replicas "$worker")" != 0 ]]; then
        docker service scale --detach=true "$worker=0" >/dev/null || return 1
        wait_for_worker_stop || return 1
    fi

    current_backend=$(service_image "$backend") || return 1
    if [[ "$current_backend" == "$image" ]]; then
        docker service rollback --detach=true "$backend" >/dev/null || return 1
        wait_for_update "$backend" rollback_completed || return 1
    fi
    [[ "$(service_image "$backend")" == "$previous_ref" ]] || return 1
    wait_for_task "$backend" "$previous_id" healthy && ready || return 1

    if [[ "$worker_was_running" == true ]] && worker_service_exists; then
        [[ "$(service_image "$worker")" == "$previous_ref" ]] || return 1
        if [[ "$(service_replicas "$worker")" == 0 ]]; then
            docker service scale --detach=true "$worker=1" >/dev/null || return 1
        fi
        verify_worker_stability "$previous_id"
    elif [[ "$worker_was_running" == true ]]; then
        return 1
    fi
}

lock_dir=/tmp/alexandria-swarm-release.lock
mkdir "$lock_dir" || fail "An Alexandria deployment lock already exists at $lock_dir."
rollout_started=false
worker_was_running=false
finish() {
    local code=$?
    trap - EXIT
    if [[ "$code" != 0 && "$rollout_started" == true ]]; then
        if restore_previous_images; then
            printf 'Previous Alexandria application tasks restored.\n' >&2
        else
            printf 'Automatic application rollback could not be verified. Inspect the backend and legacy worker service.\n' >&2
        fi
    fi
    rmdir "$lock_dir"
    exit "$code"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

[[ "$(docker info --format '{{.Swarm.ControlAvailable}} {{.Swarm.Nodes}}')" == 'true 1' ]] ||
    fail 'Use the Alexandria single-node Swarm manager.'
[[ "$(service_replicas "$backend")" == 1 ]] ||
    fail 'Expected one Alexandria backend replica.'
previous_ref=$(service_image "$backend")
if worker_service_exists; then
    worker_replicas=$(service_replicas "$worker")
    [[ "$worker_replicas" == 0 || "$worker_replicas" == 1 ]] ||
        fail 'Expected zero or one legacy worker replica.'
    if [[ "$worker_replicas" == 1 ]]; then
        [[ "$(service_image "$worker")" == "$previous_ref" ]] ||
            fail 'An active legacy worker must use the backend image.'
        worker_was_running=true
    fi
fi
previous_id=$(docker image inspect --format '{{.Id}}' "$previous_ref")
wait_for_task "$backend" "$previous_id" healthy && ready ||
    fail 'The current Alexandria deployment is not healthy.'
if [[ "$worker_was_running" == true ]]; then
    wait_for_task "$worker" "$previous_id" running ||
        fail 'The active legacy worker is not healthy.'
    legacy_worker_task=$(running_task "$worker") ||
        fail 'The active legacy worker task is missing.'
    [[ "$legacy_worker_task" =~ ^[a-f0-9]+$ ]] ||
        fail 'The active legacy worker task is not running.'
    legacy_queue_enabled=$(maintenance_queue_enabled_for_task "$legacy_worker_task") ||
        fail 'Could not read the active legacy worker queue setting.'
    [[ "$legacy_queue_enabled" == enabled || "$legacy_queue_enabled" == disabled ]] ||
        fail 'The active legacy worker queue setting is invalid.'
    backend_queue_enabled=$(maintenance_queue_enabled) ||
        fail 'Could not read the backend queue setting.'
    [[ "$backend_queue_enabled" == enabled || "$backend_queue_enabled" == disabled ]] ||
        fail 'The backend queue setting is invalid.'
    if [[ "$legacy_queue_enabled" == enabled &&
        "$backend_queue_enabled" != enabled ]]; then
        fail 'The active legacy worker has queue processing enabled, but the backend does not.'
    fi
else
    legacy_queue_enabled=disabled
fi

tag="$repository:$version"
docker pull --platform linux/arm64 "$tag"
image=$(docker image inspect "$tag" | jq -er --arg repository "$repository" --arg version "$version" '
    .[0] | select(.Os == "linux" and .Architecture == "arm64")
    | select(.Config.Labels["org.opencontainers.image.version"] == $version)
    | select(.Config.Labels["org.opencontainers.image.source"] == "https://github.com/heterarchy-systems/heterarchy-alexandria")
    | select(.Config.Labels["org.opencontainers.image.revision"] | test("^[0-9a-f]{40}$"))
    | [.RepoDigests[] | select(startswith($repository + "@sha256:"))] | unique
    | if length == 1 then .[0] else error("expected one published manifest digest") end')
[[ "$image" =~ @sha256:[a-f0-9]{64}$ ]] || fail 'Expected one published manifest digest.'
target_id=$(docker image inspect --format '{{.Id}}' "$image")
docker run --rm --pull=never --network none \
    --entrypoint /app/.venv/bin/python "$image" \
    -c 'from app.operations.workers.redis_maintenance_worker import maintenance_worker_lifespan; assert callable(maintenance_worker_lifespan)' ||
    fail 'The selected image does not include the integrated maintenance consumer.'
if [[ "$image" == "$previous_ref" ]]; then
    printf 'Alexandria %s is already deployed at %s.\n' "$version" "$image"
    exit 0
fi

postgres_task=$(running_task "$postgres")
[[ "$postgres_task" =~ ^[a-f0-9]+$ ]] || fail 'Expected one running PostgreSQL task.'
current_schema=$(docker exec "$postgres_task" /bin/sh -ec '
    . /run/secrets/settings
    exec psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
        -c "select version_num from alembic_version"
')
target_schema=$(docker run --rm --pull=never --network none --entrypoint /app/.venv/bin/alembic \
    "$image" heads | awk '$2 == "(head)" { print $1 }')
[[ "$current_schema" =~ ^[A-Za-z0-9_]+$ && "$current_schema" == "$target_schema" ]] ||
    fail 'The image changes the database schema. Use a separate backed-up migration before this rollout.'

if [[ "$worker_was_running" == true ]]; then
    if [[ "$legacy_queue_enabled" == enabled ]]; then
        require_no_pending_jobs
    fi
fi

rollout_started=true
if [[ "$worker_was_running" == true ]]; then
    docker service scale --detach=true "$worker=0" >/dev/null
    wait_for_worker_stop
    if [[ "$legacy_queue_enabled" == enabled ]]; then
        require_no_pending_jobs
    fi
fi
docker service update --detach=true --with-registry-auth --no-resolve-image \
    --update-order stop-first --update-failure-action pause --update-monitor 15s \
    --stop-grace-period 120s \
    --entrypoint "$entrypoint" --args backend --image "$image" "$backend" >/dev/null
wait_for_update "$backend" completed
wait_for_task "$backend" "$target_id" healthy
ready
backend_queue_enabled=$(maintenance_queue_enabled) ||
    fail 'Could not read the backend queue setting after rollout.'
case "$backend_queue_enabled" in
    enabled)
        wait_for_maintenance_consumer ||
            fail 'The integrated maintenance consumer did not become active.'
        ;;
    disabled)
        printf 'Maintenance queue processing is disabled in backend settings.\n'
        ;;
    *)
        fail 'The backend queue setting is invalid after rollout.'
        ;;
esac
if worker_service_exists; then
    [[ "$(service_replicas "$worker")" == 0 ]] ||
        fail 'The legacy worker resumed while the integrated backend was starting.'
    printf 'Legacy worker service is stopped at zero replicas. Remove it later with the updated stack definition.\n'
fi
rollout_started=false
printf 'Deployed Alexandria %s at %s.\n' "$version" "$image"
