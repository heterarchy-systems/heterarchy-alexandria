#!/usr/bin/env bash
set -euo pipefail

image_ref=${1:?expected local or registry image reference}
expected_version=${2:?expected backend project version}
expected_revision=${3:?expected source revision}
expected_created=${4:?expected RFC 3339 build timestamp}

assert_label() {
  local label=$1
  local expected=$2
  local actual
  actual=$(docker image inspect --format="{{ index .Config.Labels \"$label\" }}" "$image_ref")
  if [[ "$actual" != "$expected" ]]; then
    printf 'image label %s expected %s, found %s\n' "$label" "$expected" "$actual" >&2
    exit 1
  fi
}

platform=$(docker image inspect --format='{{.Os}}/{{.Architecture}}' "$image_ref")
if [[ "$platform" != "linux/arm64" ]]; then
  printf 'expected linux/arm64 image, found %s\n' "$platform" >&2
  exit 1
fi

assert_label org.opencontainers.image.source https://github.com/heterarchy-systems/heterarchy-alexandria
assert_label org.opencontainers.image.version "$expected_version"
assert_label org.opencontainers.image.revision "$expected_revision"
assert_label org.opencontainers.image.created "$expected_created"

docker run --rm -i --pull=never --platform linux/arm64 \
  --entrypoint /app/.venv/bin/python \
  "$image_ref" - "$expected_version" "$expected_revision" <<'PY'
import hashlib
import importlib.metadata
import os
import sys

import heterarchy_alexandria_native

from app.shared.compute.native_text_hashing import hash_text

expected_version, expected_revision = sys.argv[1:]
assert importlib.metadata.version("heterarchy-alexandria") == expected_version
assert os.environ.get("SERVICE_RUNTIME_REVISION") == expected_revision
assert heterarchy_alexandria_native.compute_contract_version() == 3

sample = "heterarchy-alexandria-ghcr-release-smoke"
expected_hash = hashlib.sha256(sample.encode("utf-8")).hexdigest()
actual_hash = hash_text(sample)
assert actual_hash == expected_hash, (actual_hash, expected_hash)
print(f"package={expected_version} native_contract={heterarchy_alexandria_native.compute_contract_version()} native_sha256={actual_hash}")
PY
