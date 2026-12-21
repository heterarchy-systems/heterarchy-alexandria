"""Lifecycle recall contract tests for Context and Obsidian sources."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import anyio
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)
from tests.memory.context_services import create_context_services
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    is_recall_visible,
)
from app.memory.interface.schemas.context.context_search_schema import (
    ContextSearchRequest,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.shared.infrastructure.database import Database
from app.shared.serialization.orjson_codec import dumps_json


@asynccontextmanager
async def _temporary_database(path: Path) -> AsyncIterator[Database]:
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        yield database
    finally:
        await database.shutdown()


def test_explicit_archived_recall_preserves_default_and_scope_safety(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[list[str], list[str], list[str]]:
        async with (
            _temporary_database(tmp_path / "lifecycle.db") as database,
            database.session() as session,
        ):
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
            )
            vault_path = tmp_path / "vault"
            await seed_obsidian_context(
                session,
                vault_path,
                note_id="archived_alpha",
                title="Archived alpha",
                body="# Archived alpha\n\nadministrative archived recall alpha",
                project="alpha",
                status="archived",
            )
            await seed_obsidian_context(
                session,
                vault_path,
                note_id="archived_beta",
                title="Archived beta",
                body="# Archived beta\n\nadministrative archived recall beta",
                project="beta",
                status="archived",
            )

            default_pack = await service.retrieval.search(
                query="administrative archived recall",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
            )
            archived_pack = await service.retrieval.search(
                query="administrative archived recall",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                include_lifecycle_statuses=[ContextRecallLifecycleStatus.ARCHIVED],
            )
            scoped_pack = await service.retrieval.search(
                query="administrative archived recall",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                project="alpha",
                include_scopes=[ContextScope.PROJECT],
                include_lifecycle_statuses=[ContextRecallLifecycleStatus.ARCHIVED],
            )
            return (
                [match.context.id for match in default_pack.matches],
                [match.context.id for match in archived_pack.matches],
                [match.context.id for match in scoped_pack.matches],
            )

    default_ids, archived_ids, scoped_ids = anyio.run(scenario)

    assert default_ids == []
    assert sorted(archived_ids) == ["obsidian:archived_alpha", "obsidian:archived_beta"]
    assert scoped_ids == ["obsidian:archived_alpha"]


def test_explicit_pending_review_recall_keeps_saved_default_compatibility(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[list[str], list[str], str, str]:
        async with (
            _temporary_database(tmp_path / "pending.db") as database,
            database.session() as session,
        ):
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
            )
            saved = await seed_obsidian_context(
                session,
                tmp_path / "vault",
                note_id="lifecycle_saved",
                title="Saved lifecycle note",
                body="# Saved\n\nlifecycle compatibility saved",
            )
            pending = await seed_obsidian_context(
                session,
                tmp_path / "vault",
                note_id="lifecycle_pending",
                title="Pending lifecycle note",
                body="# Pending\n\nlifecycle compatibility pending",
                status="pending_review",
            )
            default_pack = await service.retrieval.search(
                query="lifecycle compatibility",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
            )
            pending_pack = await service.retrieval.search(
                query="lifecycle compatibility",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                include_lifecycle_statuses=[
                    ContextRecallLifecycleStatus.PENDING_REVIEW
                ],
            )
            return (
                [match.context.id for match in default_pack.matches],
                [match.context.id for match in pending_pack.matches],
                saved,
                pending,
            )

    default_ids, pending_ids, saved_id, pending_id = anyio.run(scenario)

    assert default_ids == [saved_id]
    assert pending_ids == [pending_id]


def test_obsidian_administrative_statuses_remain_index_safe() -> None:
    now = datetime(2026, 7, 22, tzinfo=UTC)
    note = ObsidianFileORM(
        note_id="note-1",
        relative_path="Memory/note-1.md",
        alexandria_type=AlexandriaNoteType.CONTEXT.value,
        title="Lifecycle note",
        status="superseded",
        tags=[],
        project="alpha",
        source="Hermes",
        content_hash="hash",
        frontmatter_json={},
        body="content",
        index_status=ObsidianIndexStatus.INDEXED.value,
        error_message=None,
        size_bytes=7,
        modified_at=now,
        indexed_at=now,
    )

    assert is_recall_visible(note, None) is False
    assert (
        is_recall_visible(
            note,
            [ContextRecallLifecycleStatus.SUPERSEDED],
        )
        is True
    )

    note.status = "error"
    note.index_status = ObsidianIndexStatus.ERROR.value
    assert is_recall_visible(note, [ContextRecallLifecycleStatus.ERROR]) is False

    note.status = ""
    note.index_status = ObsidianIndexStatus.INDEXED.value
    assert is_recall_visible(note, None) is True


def test_search_request_accepts_explicit_administrative_lifecycle_statuses() -> None:
    request = ContextSearchRequest.model_validate_json(
        dumps_json(
            {
                "query": "lifecycle",
                "include_lifecycle_statuses": ["SUPERSEDED", "ARCHIVED"],
            }
        )
    )

    assert request.include_lifecycle_statuses == ["SUPERSEDED", "ARCHIVED"]


def test_daily_compacts_hidden_by_default_and_created_window_filters(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[list[str], list[str], list[str]]:
        async with (
            _temporary_database(tmp_path / "daily.db") as database,
            database.session() as session,
        ):
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
            )
            vault_path = tmp_path / "vault"
            await seed_obsidian_context(
                session,
                vault_path,
                note_id="daily_compact",
                title="2026-10-09 Daily Memory Compact",
                body="# Daily\n\ncrypto weekly decision evidence summary",
                extra_frontmatter={
                    "document_type": "temporal-memory-compact",
                    "compact_granularity": "daily",
                    "created_at": "2026-10-09T15:00:00+00:00",
                },
            )
            await seed_obsidian_context(
                session,
                vault_path,
                note_id="weekly_decision",
                title="2026-12 W02 Crypto Weekly Decision Memory",
                body="# W02\n\ncrypto weekly decision evidence summary",
                extra_frontmatter={"created_at": "2026-12-12T07:12:51+00:00"},
            )

            async def ids(**filters: object) -> list[str]:
                pack = await service.retrieval.search(
                    query="crypto weekly decision evidence",
                    strategy=RagStrategy.FTS_ONLY,
                    limit=10,
                    **filters,
                )
                return sorted(match.context.id for match in pack.matches)

            return (
                await ids(),
                await ids(include_daily_compacts=True),
                await ids(
                    include_daily_compacts=True,
                    created_after=datetime(2026, 12, 6, 15, tzinfo=UTC),
                    created_before=datetime(2026, 12, 13, 15, tzinfo=UTC),
                ),
            )

    default_ids, with_daily_ids, windowed_ids = anyio.run(scenario)

    assert default_ids == ["obsidian:weekly_decision"]
    assert with_daily_ids == ["obsidian:daily_compact", "obsidian:weekly_decision"]
    assert windowed_ids == ["obsidian:weekly_decision"]


def test_project_less_recall_covers_every_project_but_named_project_stays_isolated(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[list[str], list[str], list[str]]:
        async with (
            _temporary_database(tmp_path / "projects.db") as database,
            database.session() as session,
        ):
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
            )
            vault_path = tmp_path / "vault"
            for note_id, project in (("alpha_note", "alpha"), ("beta_note", "beta")):
                await seed_obsidian_context(
                    session,
                    vault_path,
                    note_id=note_id,
                    title=f"{project} ledger",
                    body=f"# {project}\n\nshared ledger reconciliation note",
                    project=project,
                )

            async def ids(**filters: object) -> list[str]:
                pack = await service.retrieval.search(
                    query="shared ledger reconciliation",
                    strategy=RagStrategy.FTS_ONLY,
                    limit=10,
                    **filters,
                )
                return sorted(match.context.id for match in pack.matches)

            return (
                await ids(),
                await ids(project="alpha"),
                await ids(include_scopes=[ContextScope.GLOBAL]),
            )

    any_project, alpha_only, global_only = anyio.run(scenario)

    assert any_project == ["obsidian:alpha_note", "obsidian:beta_note"]
    assert alpha_only == ["obsidian:alpha_note"]
    assert global_only == []
