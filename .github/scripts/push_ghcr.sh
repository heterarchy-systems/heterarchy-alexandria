#!/usr/bin/env bash
set -euo pipefail

image=${1:?expected GHCR image reference}
version=${2:?expected numeric project version}

if [[ "$image" != "ghcr.io/heterarchy-systems/heterarchy-alexandria" ]]; then
  printf 'refusing unexpected image repository: %s\n' "$image" >&2
  exit 2
fi
if [[ ! "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
  printf 'refusing non-numeric SemVer tag: %s\n' "$version" >&2
  exit 2
fi

push_log=$(mktemp)
trap 'rm -f "$push_log"' EXIT

push_and_read_digest() {
  local tag=$1
  : > "$push_log"
  docker push "$image:$tag" 2>&1 | tee "$push_log" >&2 || return 1
  sed -nE 's/.*digest: (sha256:[0-9a-f]{64}).*/\1/p' "$push_log" | tail -n 1
}

version_digest=$(push_and_read_digest "$version")
if [[ ! "$version_digest" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  printf 'could not read numeric image digest from docker push output\n' >&2
  exit 1
fi

docker tag "$image:$version" "$image:latest"
latest_digest=$(push_and_read_digest latest)
if [[ "$latest_digest" != "$version_digest" ]]; then
  printf 'numeric and latest pushes produced different digests\n' >&2
  exit 1
fi

printf '%s\n' "$version_digest"
