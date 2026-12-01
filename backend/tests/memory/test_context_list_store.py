"""Tag filtering behavior of the SQL Context list store."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from tests.memory.context_seed import seed_context

from app.memory.domain.event_enum.context_enums import ContextKind
from app.memory.infrastructure.repositories.contexts.records.context_record_query_store import (
    ContextRecordQueryStore,
)
from app.shared.infrastructure.database import Database


@asynccontextmanager
async def _temporary_database() -> AsyncIterator[Database]:
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        yield database
    finally:
        await database.shutdown()


def test_context_list_filters_tags_by_exact_membership() -> None:
    """Tag filtering should not match substrings inside other tag names."""

    async def scenario() -> None:
        async with _temporary_database() as database, database.session() as session:
            exact = await seed_context(
                session,
                kind=ContextKind.HANDOFF,
                title="API handoff",
                content="# API handoff\n\nAPI context.",
                tags=["api"],
            )
            await seed_context(
                session,
                kind=ContextKind.HANDOFF,
                title="Capistrano handoff",
                content="# Capistrano handoff\n\nDeployment context.",
                tags=["capistrano"],
            )
            await session.commit()

            listed, total = await ContextRecordQueryStore(session).list_all(
                limit=50, offset=0, tag="api"
            )

        assert total == 1
        assert [item.id for item in listed] == [exact.id]

    anyio.run(scenario)


def test_context_list_treats_sql_like_tag_filter_as_data() -> None:
    """Tag filtering should bind SQL-looking values instead of widening results."""

    async def scenario() -> None:
        async with _temporary_database() as database, database.session() as session:
            sql_like_tag = "rag' OR 1=1 --"
            exact = await seed_context(
                session,
                kind=ContextKind.HANDOFF,
                title="SQL-looking tag handoff",
                content="# SQL-looking tag\n\nInjection-looking tag context.",
                tags=[sql_like_tag],
            )
            await seed_context(
                session,
                kind=ContextKind.HANDOFF,
                title="Plain tag handoff",
                content="# Plain tag\n\nPlain tag context.",
                tags=["rag"],
            )
            await session.commit()

            listed, total = await ContextRecordQueryStore(session).list_all(
                limit=50, offset=0, tag=sql_like_tag
            )

        assert total == 1
        assert [item.id for item in listed] == [exact.id]

    anyio.run(scenario)
