#!/usr/bin/env bash

resolve_postgres_container() {
  if [[ -n "${ALEXANDRIA_POSTGRES_CONTAINER:-}" ]]; then
    printf '%s\n' "$ALEXANDRIA_POSTGRES_CONTAINER"
    return
  fi

  local swarm_tasks compose_running
  swarm_tasks=$(docker ps --filter label=com.docker.swarm.service.name=alexandria_alexandria-postgres --format '{{.ID}}') \
    || fail "cannot inspect running Docker tasks"
  compose_running=$(docker inspect -f '{{.State.Running}}' alexandria-postgres 2>/dev/null) || compose_running=false

  if [[ "$compose_running" == true && -z "$swarm_tasks" ]]; then
    printf '%s\n' alexandria-postgres
  elif [[ "$compose_running" != true && "$swarm_tasks" =~ ^[0-9a-f]+$ ]]; then
    printf '%s\n' "$swarm_tasks"
  else
    fail "expected exactly one running Alexandria PostgreSQL container"
  fi
}

postgres_exec() {
  local options=()
  if [[ "$1" == -i ]]; then
    options=(-i)
    shift
  fi
  docker exec ${options[@]+"${options[@]}"} "$POSTGRES_CONTAINER" sh -eu -c '
    if [ -r /run/secrets/settings ]; then
      . /run/secrets/settings
    fi
    exec "$@"
  ' sh "$@"
}
