#!/usr/bin/env bash
set -euo pipefail

mode=up
case "${1:-}" in
    "") ;;
    --restart) mode=restart ;;
    *)
        printf 'Usage: %s [--restart]\n' "$0" >&2
        exit 2
        ;;
esac
if [[ $# -gt 1 ]]; then
    printf 'Usage: %s [--restart]\n' "$0" >&2
    exit 2
fi

root=$(cd "$(dirname "$0")/.." && pwd)
ingress_cfg="$root/deploy/swarm-ingress.cfg"
ingress_name=alexandria-swarm-ingress
ingress_network=alexandria_internal
ingress_image=${ALEXANDRIA_SWARM_INGRESS_IMAGE:-haproxy:3.2-alpine}

postgres=alexandria_alexandria-postgres
backend=alexandria_alexandria-backend

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

for cmd in docker curl jq; do
    command -v "$cmd" >/dev/null 2>&1 || fail "Required command is missing: $cmd"
done
[[ -f "$ingress_cfg" ]] || fail "Missing ingress configuration: $ingress_cfg"

release_lock=/tmp/alexandria-swarm-release.lock
[[ ! -d "$release_lock" ]] || fail "A Swarm release rollout lock exists at $release_lock."

lock_root=${TMPDIR:-/tmp}
lock_dir="${lock_root%/}/alexandria-swarm-up.lock"
mkdir "$lock_dir" || fail "Another Alexandria Swarm startup is already running ($lock_dir)."
cleanup() {
    rmdir "$lock_dir" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

[[ "$(docker info --format '{{.Swarm.ControlAvailable}} {{.Swarm.Nodes}}' 2>/dev/null || true)" == 'true 1' ]] ||
    fail 'Docker Swarm manager (single-node) is not active.'

for service in "$postgres" "$backend"; do
    docker service inspect "$service" >/dev/null 2>&1 ||
        fail "Swarm service $service does not exist. Deploy the stack first (see deploy/README.md)."
done
docker network inspect "$ingress_network" >/dev/null 2>&1 ||
    fail "Swarm network $ingress_network does not exist. Deploy the stack first (see deploy/README.md)."

service_image() {
    docker service inspect --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}' "$1"
}

service_replicas() {
    docker service inspect --format '{{.Spec.Mode.Replicated.Replicas}}' "$1"
}

running_task() {
    docker ps --filter "label=com.docker.swarm.service.name=$1" --format '{{.ID}}'
}

task_image() {
    docker container inspect --format '{{.Image}}' "$1"
}

task_health() {
    docker container inspect --format \
        '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$1"
}

find_local_image_by_prefix() {
    local prefix=$1
    docker image ls --no-trunc --format '{{.ID}}' |
        awk -v p="sha256:$prefix" 'index($0, p) == 1 { print; exit }'
}

ensure_service_image() {
    local service=$1 image prefix matched_id
    image=$(service_image "$service")
    if docker image inspect "$image" >/dev/null 2>&1; then
        return 0
    fi

    if [[ "$image" =~ ^alexandria-swarm/[^:]+:([0-9a-f]{12,64})$ ]]; then
        prefix=${BASH_REMATCH[1]}
        matched_id=$(find_local_image_by_prefix "$prefix")
        if [[ -n "$matched_id" ]]; then
            docker tag "$matched_id" "$image"
            printf 'Restored local image tag %s from %s.\n' "$image" "$matched_id"
            return 0
        fi
    fi

    fail "Missing local image $image for $service."
}

is_task_healthy() {
    local service=$1 expected_id=$2 previous_tasks=${3:-} task
    [[ "$(service_replicas "$service")" == 1 ]] || return 1
    task=$(running_task "$service") || return 1
    [[ "$task" =~ ^[a-f0-9]+$ ]] || return 1
    if [[ -n "$previous_tasks" ]] && printf '%s\n' "$previous_tasks" | grep -qxF "$task"; then
        return 1
    fi
    [[ "$(task_image "$task")" == "$expected_id" ]] || return 1
    [[ "$(task_health "$task")" == healthy ]]
}

ensure_service_ready() {
    local service=$1 expected_image=$2 force_restart=$3
    local expected_id update_state previous_tasks=""

    [[ "$(service_replicas "$service")" == 1 ]] ||
        fail "Expected 1 replica for $service (found $(service_replicas "$service"))."
    expected_id=$(docker image inspect --format '{{.Id}}' "$expected_image")

    if [[ "$force_restart" == false ]] && is_task_healthy "$service" "$expected_id"; then
        update_state=$(docker service inspect --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' "$service")
        if [[ "$update_state" != paused && "$update_state" != rollback_paused ]]; then
            printf '%s is already healthy.\n' "$service"
            return 0
        fi
    fi

    previous_tasks=$(running_task "$service" || true)
    if [[ "$force_restart" == true ]]; then
        printf 'Restarting %s...\n' "$service"
    else
        printf 'Starting %s...\n' "$service"
    fi
    docker service update --detach=true --no-resolve-image --force "$service" >/dev/null

    for _ in {1..90}; do
        update_state=$(docker service inspect --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' "$service") ||
            fail "Failed to inspect $service during update."
        case "$update_state" in
            paused|rollback_paused)
                docker service logs --tail 30 "$service" >&2 || true
                fail "Swarm update failed for $service ($update_state)."
                ;;
        esac
        if [[ -z "$update_state" || "$update_state" == completed ]] &&
            is_task_healthy "$service" "$expected_id" "$previous_tasks"; then
            printf '%s is healthy.\n' "$service"
            return 0
        fi
        sleep 2
    done

    docker service logs --tail 30 "$service" >&2 || true
    fail "$service did not become healthy within 180s."
}

ensure_ingress() {
    local force_restart=$1 expected_id current_id current_status has_network has_port has_mount
    if ! docker image inspect "$ingress_image" >/dev/null 2>&1; then
        printf 'Pulling %s...\n' "$ingress_image"
        docker pull "$ingress_image" >/dev/null
    fi
    expected_id=$(docker image inspect --format '{{.Id}}' "$ingress_image")

    if [[ "$force_restart" == false ]] && docker container inspect "$ingress_name" >/dev/null 2>&1; then
        current_id=$(docker container inspect --format '{{.Image}}' "$ingress_name")
        current_status=$(docker container inspect --format '{{.State.Status}}' "$ingress_name")
        has_network=$(docker container inspect --format '{{if index .NetworkSettings.Networks "'"$ingress_network"'"}}{{"ok"}}{{end}}' "$ingress_name")
        has_port=$(docker container inspect --format '{{with index .HostConfig.PortBindings "8000/tcp"}}{{range .}}{{.HostIp}}:{{.HostPort}}{{end}}{{end}}' "$ingress_name")
        has_mount=$(docker container inspect --format '{{range .Mounts}}{{if eq .Destination "/usr/local/etc/haproxy/haproxy.cfg"}}{{.Source}}{{end}}{{end}}' "$ingress_name")
        if [[ "$current_status" == running && "$current_id" == "$expected_id" &&
            "$has_network" == ok && "$has_port" == 127.0.0.1:8000 &&
            ( "$has_mount" == "$ingress_cfg" || "$has_mount" == "/host_mnt$ingress_cfg" ) ]]; then
            printf '%s is already running.\n' "$ingress_name"
            return 0
        fi
    fi

    if docker container inspect "$ingress_name" >/dev/null 2>&1; then
        docker rm -f "$ingress_name" >/dev/null
    fi

    if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:8000 -sTCP:LISTEN >/dev/null 2>&1; then
        lsof -nP -iTCP:8000 -sTCP:LISTEN >&2 || true
        fail "Port 127.0.0.1:8000 is already in use by another process. Stop it before starting $ingress_name."
    fi

    printf 'Starting %s...\n' "$ingress_name"
    docker run --pull=never -d --name "$ingress_name" --restart unless-stopped \
        --network "$ingress_network" --publish 127.0.0.1:8000:8000 \
        --mount "type=bind,source=$ingress_cfg,target=/usr/local/etc/haproxy/haproxy.cfg,readonly" \
        "$ingress_image" >/dev/null
}

wait_for_ingress_ready() {
    local body
    for _ in {1..15}; do
        if body=$(curl --noproxy '*' --fail --silent --max-time 5 http://127.0.0.1:8000/health/ready 2>/dev/null) &&
            jq -e '.status == "ok" and .checks.app == "ok" and .checks.database == "ok"' <<<"$body" >/dev/null; then
            printf 'Readiness check passed: %s\n' "$body"
            return 0
        fi
        sleep 2
    done
    docker logs --tail 25 "$ingress_name" >&2 || true
    fail 'Alexandria ingress readiness check failed at http://127.0.0.1:8000/health/ready.'
}

force_restart=false
if [[ "$mode" == restart ]]; then
    force_restart=true
fi

ensure_service_image "$postgres"
ensure_service_image "$backend"

postgres_image=$(service_image "$postgres")
backend_image=$(service_image "$backend")

ensure_service_ready "$postgres" "$postgres_image" "$force_restart"
ensure_service_ready "$backend" "$backend_image" "$force_restart"
ensure_ingress "$force_restart"

wait_for_ingress_ready
docker stack services alexandria
printf 'Alexandria Swarm is ready at http://127.0.0.1:8000\n'
