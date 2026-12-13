"""HTTP budget-validation contract tests for the Context brief route."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import anyio
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.main import app
from app.memory.domain.event_enum.context_enums import ContextKind
from app.memory.interface.routers.context_retrieval_router import (
    router as context_retrieval_router,
)
from app.shared.infrastructure.database import Database

_BRIEF_CONTENT = (
    "# Handoff brief seed\n"
    "\n"
    "## Goal\n"
    "Deliver the budgeted context brief end to end.\n"
    "\n"
    "## Constraints\n"
    "Stay within the delivery byte budget.\n"
    "\n"
    "## Next Actions\n"
    "Run the brief router verification.\n"
)


@asynccontextmanager
async def _database_session() -> AsyncIterator[AsyncSession]:
    """Yield one PostgreSQL session fully contained in one event loop."""
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        async with database.session() as session:
            yield session
    finally:
        await database.shutdown()


async def _seed_brief_contexts() -> None:
    """Seed one recallable context for HTTP budget validation."""
    async with _database_session() as session:
        await seed_obsidian_context(
            session,
            os.environ["SERVICE_OBSIDIAN_VAULT_PATH"],
            alexandria_root=os.environ["SERVICE_ALEXANDRIA_OBSIDIAN_ROOT"],
            note_id=f"brief_seed_{uuid4().hex}",
            title="Brief seed alpha",
            body=_BRIEF_CONTENT,
            project="brief-route",
            kind=ContextKind.HANDOFF,
        )


def test_tiny_budget_fails_typed_instead_of_empty_success(tmp_path: Path) -> None:
    """A budget that cannot deliver one entry must map to a typed 422."""
    del tmp_path
    anyio.run(_seed_brief_contexts)

    with TestClient(app, raise_server_exceptions=False) as client:
        tiny = client.post(
            "/memory/contexts/retrieval/brief",
            json={
                "query": "budgeted brief",
                "limit": 5,
                "project": "brief-route",
                "include_scopes": ["PROJECT"],
                "byte_budget": 32,
            },
        )

    assert tiny.status_code == 422


def test_context_retrieval_router_omits_retired_search_route() -> None:
    """Dead POST /retrieval/search route must stay removed while brief and rag status survive."""
    registered_paths = {
        route.path
        for route in context_retrieval_router.routes
        if isinstance(route, APIRoute)
    }
    assert "/memory/contexts/retrieval/search" not in registered_paths
    assert "/memory/contexts/retrieval/brief" in registered_paths
    assert "/memory/contexts/rag/status" in registered_paths
