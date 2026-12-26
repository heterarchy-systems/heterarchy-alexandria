"""Lifecycle recall contract tests for Context and Obsidian sources."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from tests.memory.context_services import create_context_services, temporary_database
from tests.memory.obsidian_context_seed import seed_obsidian_context
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.domain.entities.context_read_models import ContextPack
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    is_recall_visible,
)
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefRequest,
)
from app.memory.interface.schemas.context.context_search_schema import (
    ContextSearchRequest,
)
from app.memory.interface.schemas.context.recall_request_schema import (
    RecallRequestSchema,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.shared.serialization.orjson_codec import dumps_json


def _temporary_database(_unused: Path | None = None):
    return temporary_database()


async def _search(
    retrieval: ContextSearchService,
    *,
    query: str,
    strategy: RagStrategy,
    limit: int,
    project: str | None = None,
    include_scopes: list[ContextScope] | None = None,
    include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None = None,
    include_daily_compacts: bool = False,
    report_period: str | None = None,
    entity: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
) -> ContextPack:
    """Search with every filter this module does not exercise switched off."""
    return await retrieval.search(
        query=query,
        strategy=strategy,
        limit=limit,
        project=project,
        kind=None,
        include_scopes=include_scopes,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        include_lifecycle_statuses=include_lifecycle_statuses,
        prefer_memory_functions=None,
        include_daily_compacts=include_daily_compacts,
        report_period=report_period,
        entity=entity,
        created_after=created_after,
        created_before=created_before,
    )


async def _backdate(
    session: AsyncSession, vault_path: Path, created_at: dict[str, str]
) -> None:
    """Edit the server-owned creation time in the source, then reindex it."""
    for path in vault_path.rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        for note_id, value in created_at.items():
            if re.search(rf"^id: {note_id}$", text, flags=re.MULTILINE):
                text, replaced = re.subn(
                    r"^created_at: .*$",
                    f"created_at: '{value}'",
                    text,
                    flags=re.MULTILINE,
                )
                assert replaced == 1
                path.write_text(text, encoding="utf-8")
    runtime = create_test_obsidian_runtime(
        repository=create_obsidian_index_repositories(session=session),
        vault_path=str(vault_path),
    )
    result = await runtime.vault.reindex()
    assert result.errors == ()
    await session.commit()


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
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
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

            default_pack = await _search(
                service.retrieval,
                query="administrative archived recall",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
            )
            archived_pack = await _search(
                service.retrieval,
                query="administrative archived recall",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                include_lifecycle_statuses=[ContextRecallLifecycleStatus.ARCHIVED],
            )
            scoped_pack = await _search(
                service.retrieval,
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
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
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
            default_pack = await _search(
                service.retrieval,
                query="lifecycle compatibility",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
            )
            pending_pack = await _search(
                service.retrieval,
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
                "entity": " NVDA ",
            }
        )
    )

    assert request.include_lifecycle_statuses == ["SUPERSEDED", "ARCHIVED"]
    assert request.entity == "NVDA"
    assert "entity" not in ContextSearchRequest(query="lifecycle").model_dump()
    explicit_none = ContextSearchRequest.model_validate(
        {"query": "lifecycle", "entity": None}
    )
    assert "entity" not in explicit_none.model_dump()

    brief = ContextBriefRequest.model_validate(
        {
            "query": "lifecycle",
            "byte_budget": 128,
            "record_budget": 1,
            "entity": " TSLA ",
        }
    )
    assert brief.entity == "TSLA"

    recall = RecallRequestSchema.model_validate(
        {"query": "lifecycle", "entity": " AAPL "}
    )
    assert recall.to_contract().entity == "AAPL"
    assert "entity" not in RecallRequestSchema(query="lifecycle").model_dump()

    with pytest.raises(ValidationError):
        ContextSearchRequest.model_validate({"query": "lifecycle", "entity": "   "})
    with pytest.raises(ValidationError):
        RecallRequestSchema.model_validate({"query": "lifecycle", "entity": "X" * 256})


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
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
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
                },
            )
            await seed_obsidian_context(
                session,
                vault_path,
                note_id="weekly_decision",
                title="2026-12 W02 Crypto Weekly Decision Memory",
                body="# W02\n\ncrypto weekly decision evidence summary",
            )
            await _backdate(
                session,
                vault_path,
                {
                    "daily_compact": "2026-10-09T15:00:00+00:00",
                    "weekly_decision": "2026-12-12T07:12:51+00:00",
                },
            )

            async def ids(
                *,
                include_daily_compacts: bool = False,
                created_after: datetime | None = None,
                created_before: datetime | None = None,
            ) -> list[str]:
                pack = await _search(
                    service.retrieval,
                    query="crypto weekly decision evidence",
                    strategy=RagStrategy.FTS_ONLY,
                    limit=10,
                    include_daily_compacts=include_daily_compacts,
                    created_after=created_after,
                    created_before=created_before,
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


def test_late_report_uses_declared_period_without_matching_another_issue(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        async with temporary_database() as db, db.session() as session:
            for key, period, entity in (
                ("late", "2026-12-W02", "NVDA"),
                ("neighbor", "2026-12-W01", "NVDA"),
                ("daily", "2026-12-12", "TSLA"),
            ):
                await seed_obsidian_context(
                    session,
                    tmp_path,
                    note_id=key,
                    title=f"Weekly {key}",
                    body=f"weekly evidence {key}",
                    extra_frontmatter={
                        "week" if "-W" in period else "date": period,
                        "entity": f" {entity} " if key == "late" else entity,
                    },
                )
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
            ).retrieval
            for period, entity, expected in (
                ("2026-12-W02", "NVDA", "late"),
                ("2026-12-12", "TSLA", "daily"),
            ):
                pack = await _search(
                    service,
                    query="weekly evidence",
                    strategy=RagStrategy.FTS_ONLY,
                    report_period=period,
                    entity=entity,
                    limit=1,
                )
                assert [item.context.id for item in pack.matches] == [
                    f"obsidian:{expected}"
                ]
            mismatch = await _search(
                service,
                query="Weekly late",
                strategy=RagStrategy.TITLE_ONLY,
                report_period="2026-12-W01",
                entity="nvda",
                limit=1,
            )
            assert not mismatch.matches

    anyio.run(scenario)


def test_title_route_never_substitutes_a_nearby_date_or_other_project(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        async with temporary_database() as db, db.session() as session:
            title = "Market bulletin 2026-11-08"
            # Same-title restricted rows sort ahead of the visible note and fill the SQL cap.
            for i in range(5):
                await seed_obsidian_context(
                    session,
                    tmp_path,
                    note_id=f"private-{i}",
                    project="alpha",
                    relative_path=f"Alexandria/alpha/private-{i}.md",
                    title=title,
                    body=f"Restricted {i}",
                    user_id="owner",
                    extra_frontmatter={"entity": "BTC", "visibility": "USER"},
                )
            for note, project, label, entity in (
                ("wanted", "alpha", title, "BTC"),
                ("same", "beta", title, "BTC"),
                ("neighbor", "alpha", "Market bulletin 2026-11-09", "ETH"),
            ):
                await seed_obsidian_context(
                    session,
                    tmp_path,
                    note_id=note,
                    project=project,
                    relative_path=f"Alexandria/{project}/{note}.md",
                    title=label,
                    body=f"{note}: {title} review",
                    extra_frontmatter={"entity": entity},
                )
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
            ).retrieval
            exact = await _search(
                service,
                query=title,
                project="alpha",
                entity="BTC",
                strategy=RagStrategy.HYBRID,
                limit=1,
            )
            assert [m.context.id for m in exact.matches] == ["obsidian:wanted"]
            assert exact.effective_strategy is RagStrategy.TITLE_ONLY
            missing = await _search(
                service,
                query="Market bulletin 2026-11-07",
                project="alpha",
                entity="BTC",
                strategy=RagStrategy.TITLE_ONLY,
                limit=5,
            )
            assert not missing.matches
            ambiguous = await _search(
                service,
                query=title,
                entity="BTC",
                strategy=RagStrategy.TITLE_ONLY,
                limit=1,
            )
            assert ambiguous.warnings and len(ambiguous.matches) == 1
            assert ambiguous.matches[0].score == 0.0

    anyio.run(scenario)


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
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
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

            async def ids(
                *,
                project: str | None = None,
                include_scopes: list[ContextScope] | None = None,
            ) -> list[str]:
                pack = await _search(
                    service.retrieval,
                    query="shared ledger reconciliation",
                    strategy=RagStrategy.FTS_ONLY,
                    limit=10,
                    project=project,
                    include_scopes=include_scopes,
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
