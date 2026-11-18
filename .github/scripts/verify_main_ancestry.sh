#!/usr/bin/env bash
set -euo pipefail

commit=${1:?expected tagged commit SHA}
checkout_commit=$(git rev-parse --verify 'HEAD^{commit}')

if [[ "$checkout_commit" != "$commit" ]]; then
  printf 'checked out commit %s does not match release commit %s\n' "$checkout_commit" "$commit" >&2
  exit 1
fi

main_ref=refs/remotes/origin/main
if ! git show-ref --verify --quiet "$main_ref"; then
  printf 'main ref %s is unavailable in the full checkout\n' "$main_ref" >&2
  exit 1
fi
if ! git merge-base --is-ancestor "$commit" "$main_ref"; then
  printf 'release commit %s is not an ancestor of origin/main\n' "$commit" >&2
  exit 1
fi
