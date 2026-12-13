#!/usr/bin/env bash

resolve_postgres_container() {
  if [[ -n "${ALEXANDRIA_POSTGRES_CONTAINER:-}" ]]; then
    printf '%s\n' "$ALEXANDRIA_POSTGRES_CONTAINER"
    return
  fi

  local compose_running
  compose_running=$(docker inspect -f '{{.State.Running}}' alexandria-postgres 2>/dev/null) || compose_running=false

  if [[ "$compose_running" == true ]]; then
    printf '%s\n' alexandria-postgres
  else
    fail "expected running alexandria-postgres Docker Compose container"
  fi
}

postgres_exec() {
  local options=()
  if [[ "$1" == -i ]]; then
    options=(-i)
    shift
  fi
  docker exec ${options[@]+"${options[@]}"} "$POSTGRES_CONTAINER" sh -eu -c '
    exec "$@"
  ' sh "$@"
}
