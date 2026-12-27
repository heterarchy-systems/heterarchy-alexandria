"""PostgreSQL database lifecycle contracts."""

from __future__ import annotations

import os

import anyio
import pytest
from sqlalchemy import text

from app.shared.infrastructure.database import Database


def test_database_rejects_non_postgresql_urls() -> None:
    """Runtime persistence must not accept SQLite compatibility URLs."""
    with pytest.raises(ValueError, match="PostgreSQL only"):
        Database(database_url="sqlite+aiosqlite:///:memory:")


def test_database_session_applies_hnsw_scan_settings() -> None:
    """Live PostgreSQL sessions should inherit the configured planner and HNSW policy."""

    async def scenario() -> tuple[str, str, str, str]:
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session_factory()() as session:
                plan_cache_mode = await session.scalar(text("SHOW plan_cache_mode"))
                iterative_scan = await session.scalar(text("SHOW hnsw.iterative_scan"))
                ef_search = await session.scalar(text("SHOW hnsw.ef_search"))
                max_scan_tuples = await session.scalar(
                    text("SHOW hnsw.max_scan_tuples")
                )
            return (
                str(plan_cache_mode),
                str(iterative_scan),
                str(ef_search),
                str(max_scan_tuples),
            )
        finally:
            await database.shutdown()

    assert anyio.run(scenario) == (
        "force_custom_plan",
        "relaxed_order",
        "200",
        "60000",
    )
