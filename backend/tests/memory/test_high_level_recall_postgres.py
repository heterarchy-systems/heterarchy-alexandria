"""Real PostgreSQL retrieval evidence for high-level recall routing."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import anyio
from sqlalchemy import event
from tests.contract_builder import build
from tests.memory.context_embedding_test_providers import KeywordEmbeddingProvider
from tests.memory.context_services import create_context_services, temporary_database
from tests.memory.noop_collaborators import noop_session_rollback
from tests.memory.obsidian_context_seed import seed_obsidian_context
from tests.memory.test_high_level_recall import _ExactEmpty

from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.recall.recall_service import RecallService
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.domain.contracts.recall_contracts import RecallRequest
from app.memory.domain.entities.recall import RecallResult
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
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


def _recall_service(context_service: ContextSearchService) -> RecallService:
    return RecallService(
        context_service=context_service,
        temporal_recall_service=MemoryTemporalRecallService(context_service),
        exact_selector_resolver=_ExactEmpty(),
        session_rollback=noop_session_rollback,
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
        async with temporary_database() as database, database.session() as session:
            context_service = create_context_services(
                session=session,
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                embedding_provider=provider,
                vector_retrieval_enabled=True,
            )
            primary = await seed_obsidian_context(
                session,
                vault_path,
                note_id="recall_primary",
                title="Current architecture decision",
                body="# Current architecture\n\nsemantic-target evidence. "
                + "architecture decision " * 6,
                project="alexandria",
                scope=ContextScope.PROJECT,
                kind=ContextKind.RESEARCH,
            )
            await seed_obsidian_context(
                session,
                vault_path,
                note_id="future",
                title="Next release",
                body="semantic-target future version",
                project="alexandria",
                kind=ContextKind.DECISION,
                extra_frontmatter={"valid_from": "2099-01-01T00:00:00Z"},
            )
            weak = await seed_obsidian_context(
                session,
                vault_path,
                note_id="weak",
                title="Earlier release",
                body="Different vocabulary",
                project="alexandria",
                kind=ContextKind.DECISION,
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
            lexical = build(
                RecallRequest,
                query="architecture decision",
                project="alexandria",
                strategy=RagStrategy.FTS_ONLY,
                include_scopes=(ContextScope.PROJECT,),
                scope_mode=RecallScopeMode.STRICT,
            )
            direct = await service.recall(lexical)
            assert direct.outcome is RecallOutcome.MATCHED
            # Neither fallback windows nor SQL token limits can certify omitted terms.
            for probe in (
                replace(
                    lexical, query="distractor nebula architecture decision satellite"
                ),
                replace(
                    lexical,
                    query="distractor nebula architecture decision satellite",
                    strategy=RagStrategy.HYBRID,
                ),
                replace(
                    lexical, query="architecture decision " * 16 + "nonexistenttarget"
                ),
            ):
                partial = await service.recall(probe)
                assert [m.match.context.id for m in partial.matches] == [primary]
                assert (
                    partial.matches[0].match.fts_score
                    == direct.matches[0].match.fts_score
                )
                assert partial.outcome is RecallOutcome.NO_CONFIDENT_MATCH
            primary_result = await service.recall(
                build(
                    RecallRequest,
                    query="query-alias",
                    project="alexandria",
                    scope_mode=RecallScopeMode.AUTO,
                )
            )
            # Both higher-scoring matches are ineligible by kind or validity.
            assert [m.match.context.id for m in primary_result.matches] == [primary]
            exploratory = build(
                RecallRequest,
                query="query-alias",
                kind=ContextKind.DECISION,
                limit=1,
                project="alexandria",
                include_scopes=(ContextScope.PROJECT,),
                strategy=RagStrategy.VECTOR_ONLY,
            )
            candidates = await service.recall(exploratory)
            assert candidates.outcome is RecallOutcome.NO_CONFIDENT_MATCH
            assert [m.match.context.id for m in candidates.matches] == [weak]
            assert candidates.warnings
            related_result = await service.recall(
                build(
                    RecallRequest,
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
    """Current recall drops superseded notes and never loads whole note bodies."""
    statements: list[str] = []

    async def scenario() -> tuple[RecallResult, str]:
        provider = KeywordEmbeddingProvider()
        vault_path = tmp_path / "vault"
        async with temporary_database() as database, database.session() as session:
            context_service = create_context_services(
                session=session,
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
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
            recall = _recall_service(context_service.retrieval)
            engine = database.engine.sync_engine
            event.listen(
                engine,
                "before_cursor_execute",
                lambda *args: statements.append(args[2]),
            )
            result = await recall.recall(
                build(
                    RecallRequest,
                    query="query-alias",
                    project="alexandria",
                    scope_mode=RecallScopeMode.AUTO,
                )
            )
            return result, current

    result, current_id = anyio.run(scenario)
    (item,) = result.matches
    assert item.match.context.id == current_id
    assert item.match.context.content == ""
    assert item.match.chunk.content
    assert statements
    assert not any("obsidian_files.body" in sql.casefold() for sql in statements)
