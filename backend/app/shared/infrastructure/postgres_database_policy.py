"""PostgreSQL connection-pool and session timeout policies."""

from __future__ import annotations

POSTGRES_POOL_SIZE = 10
POSTGRES_MAX_OVERFLOW = 10
POSTGRES_POOL_TIMEOUT_SECONDS = 30.0
POSTGRES_POOL_RECYCLE_SECONDS = 30 * 60
POSTGRES_COMMAND_TIMEOUT_SECONDS = 30.0
POSTGRES_STATEMENT_TIMEOUT_MS = 30_000
POSTGRES_LOCK_TIMEOUT_MS = 5_000
POSTGRES_IDLE_TRANSACTION_TIMEOUT_MS = 60_000
POSTGRES_PLAN_CACHE_MODE = "force_custom_plan"
POSTGRES_HNSW_ITERATIVE_SCAN = "relaxed_order"
POSTGRES_HNSW_EF_SEARCH = 200
POSTGRES_HNSW_MAX_SCAN_TUPLES = 60_000


def postgres_connect_args() -> dict[str, float | dict[str, str]]:
    """Build asyncpg connection arguments for bounded database work.

    Returns:
        Driver arguments with command, timeout, plan-cache, and HNSW scan policies.
    """
    return {
        "command_timeout": POSTGRES_COMMAND_TIMEOUT_SECONDS,
        "server_settings": {
            "application_name": "heterarchy-alexandria",
            "timezone": "UTC",
            "statement_timeout": str(POSTGRES_STATEMENT_TIMEOUT_MS),
            "lock_timeout": str(POSTGRES_LOCK_TIMEOUT_MS),
            "idle_in_transaction_session_timeout": str(
                POSTGRES_IDLE_TRANSACTION_TIMEOUT_MS
            ),
            "plan_cache_mode": POSTGRES_PLAN_CACHE_MODE,
            "hnsw.iterative_scan": POSTGRES_HNSW_ITERATIVE_SCAN,
            "hnsw.ef_search": str(POSTGRES_HNSW_EF_SEARCH),
            "hnsw.max_scan_tuples": str(POSTGRES_HNSW_MAX_SCAN_TUPLES),
        },
    }
