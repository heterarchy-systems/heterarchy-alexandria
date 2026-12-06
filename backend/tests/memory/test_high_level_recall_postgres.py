"""Real PostgreSQL retrieval evidence for high-level recall routing."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import anyio
from tests.memory.context_embedding_test_providers import KeywordEmbeddingProvider
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)
from tests.memory.context_services import create_context_services
from tests.memory.obsidian_context_seed import seed_obsidian_context
from tests.memory.test_high_level_recall import _ExactEmpty, _TemporalFake

from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.recall.recall_service import RecallService
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.domain.contracts.recall_contracts import RecallRequest
from app.memory.domain.entities.temporal_recall_entities import (
    MemoryTemporalRecallPack,
)
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.recall_enums import (
    RecallOutcome,
    RecallProjectAffinity,
    RecallRoute,
    RecallScopeMode,
)
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.shared.infrastructure.database import Database


@asynccontextmanager
async def _database() -> AsyncIterator[Database]:
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        yield database
    finally:
        await database.shutdown()


def _recall_service(context_service: ContextSearchService) -> RecallService:
    """Build the real Context retrieval path with inert unused temporal wiring."""
    temporal = _TemporalFake(
        MemoryTemporalRecallPack(
            query="",
            mode=MemoryTemporalRecallMode.CURRENT,
            as_of=None,
            strategy=RagStrategy.HYBRID,
            effective_strategy=RagStrategy.HYBRID,
            warnings=(),
            recall_scopes=(ContextScope.GLOBAL,),
            matches=(),
            context_pack="",
        )
    )
    return RecallService(
        context_service=context_service,
        temporal_recall_service=cast(MemoryTemporalRecallService, temporal),
        exact_selector_resolver=_ExactEmpty(),
    )


def test_real_postgres_semantic_fallback_and_related_project_expansion(
    tmp_path: Path,
) -> None:
    """FTS-empty paraphrase reaches vector search and related project routing."""

    async def scenario() -> tuple[
        RecallOutcome,
        RecallOutcome,
        list[RecallRoute],
        str,
        str,
    ]:
        provider = KeywordEmbeddingProvider()
        vault_path = tmp_path / "vault"
        async with _database() as database, database.session() as session:
            context_service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=provider,
                vector_retrieval_enabled=True,
            )
            primary = await seed_obsidian_context(
                session,
                vault_path,
                note_id="recall_primary",
                title="Current architecture decision",
                body="# Current architecture\n\nsemantic-target evidence.",
                project="alexandria",
                scope=ContextScope.PROJECT,
                kind=ContextKind.RESEARCH,
            )
            related = await seed_obsidian_context(
                session,
                vault_path,
                note_id="recall_related",
                title="Forge defect evidence",
                body="# Forge defect\n\nsemantic-target evidence.",
                project="forge",
                scope=ContextScope.PROJECT,
                kind=ContextKind.RESEARCH,
            )
            await context_service.maintenance.reindex_embeddings(limit=20, force=True)
            await session.commit()

            service = _recall_service(context_service.retrieval)
            primary_result = await service.recall(
                RecallRequest(
                    query="query-alias",
                    project="alexandria",
                    scope_mode=RecallScopeMode.AUTO,
                )
            )
            related_result = await service.recall(
                RecallRequest(
                    query="query-alias",
                    project="missing-primary",
                    related_projects=("forge",),
                    scope_mode=RecallScopeMode.AUTO,
                )
            )
            return (
                primary_result.outcome,
                related_result.outcome,
                [item.provenance.route for item in related_result.matches],
                f"{primary}:{related}",
                related_result.matches[0].provenance.project_affinity.value,
            )

    outcome, related_outcome, routes, ids, affinity = anyio.run(scenario)
    assert outcome is RecallOutcome.MATCHED
    assert related_outcome is RecallOutcome.MATCHED
    assert (
        RecallRoute.PRIMARY_SEMANTIC in routes
        or RecallRoute.RELATED_PROJECT_SEMANTIC in routes
    )
    assert affinity == RecallProjectAffinity.RELATED.value
    assert ids


def test_real_postgres_current_recall_filters_superseded_context(
    tmp_path: Path,
) -> None:
    """Default high-level recall applies current temporal authority before stopping."""

    async def scenario() -> tuple[tuple[str, ...], str]:
        provider = KeywordEmbeddingProvider()
        vault_path = tmp_path / "vault"
        async with _database() as database, database.session() as session:
            context_service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=provider,
                vector_retrieval_enabled=True,
            )
            _ = await seed_obsidian_context(
                session,
                vault_path,
                note_id="recall_old",
                title="Old architecture decision",
                body="# Old architecture\n\nsemantic-target evidence.",
                project="alexandria",
                scope=ContextScope.PROJECT,
                kind=ContextKind.RESEARCH,
                extra_frontmatter={
                    "recorded_at": "2026-01-01T00:00:00Z",
                    "observed_at": "2026-01-01T00:00:00Z",
                    "valid_from": "2026-01-01T00:00:00Z",
                },
            )
            current = await seed_obsidian_context(
                session,
                vault_path,
                note_id="recall_current",
                title="Current architecture decision",
                body="# Current architecture\n\nsemantic-target evidence.",
                project="alexandria",
                scope=ContextScope.PROJECT,
                kind=ContextKind.RESEARCH,
                extra_frontmatter={
                    "recorded_at": "2026-07-02T00:00:00Z",
                    "observed_at": "2026-07-02T00:00:00Z",
                    "valid_from": "2026-07-02T00:00:00Z",
                    "supersedes_context_id": "recall_old",
                },
            )
            _ = await seed_obsidian_context(
                session,
                vault_path,
                note_id="recall_old",
                title="Old architecture decision",
                body="# Old architecture\n\nsemantic-target evidence.",
                project="alexandria",
                scope=ContextScope.PROJECT,
                kind=ContextKind.RESEARCH,
                status="superseded",
                extra_frontmatter={
                    "recorded_at": "2026-01-01T00:00:00Z",
                    "observed_at": "2026-01-01T00:00:00Z",
                    "valid_from": "2026-01-01T00:00:00Z",
                    "valid_to": "2026-07-01T00:00:00Z",
                    "superseded_by_context_id": "recall_current",
                },
            )
            await context_service.maintenance.reindex_embeddings(limit=20, force=True)
            await session.commit()
            temporal_service = MemoryTemporalRecallService(
                context_service=context_service.retrieval,
            )
            recall = RecallService(
                context_service=context_service.retrieval,
                temporal_recall_service=temporal_service,
                exact_selector_resolver=_ExactEmpty(),
            )
            result = await recall.recall(
                RecallRequest(
                    query="query-alias",
                    project="alexandria",
                    scope_mode=RecallScopeMode.AUTO,
                )
            )
            return tuple(item.match.context.id for item in result.matches), current

    match_ids, current_id = anyio.run(scenario)
    assert match_ids == (current_id,)
