#!/bin/sh
set -eu

revision=${SERVICE_RUNTIME_REVISION:?missing image revision}
timestamp=${SERVICE_RUNTIME_BUILD_TIMESTAMP:?missing image build timestamp}
. /run/secrets/settings
export SERVICE_RUNTIME_REVISION="$revision"
export SERVICE_RUNTIME_EXPECTED_REVISION="$revision"
export SERVICE_RUNTIME_BUILD_TIMESTAMP="$timestamp"
SERVICE_APP_VERSION=$(/app/.venv/bin/python -c 'from importlib.metadata import version; print(version("heterarchy-alexandria"))')
export SERVICE_APP_VERSION

case "${1:-}" in
  backend)
    /app/.venv/bin/alembic upgrade head
    exec /app/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
    ;;
  *)
    printf 'Expected backend.\n' >&2
    exit 2
    ;;
esac
