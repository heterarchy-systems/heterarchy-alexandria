"""Retrieval, scope-isolation and index-maintenance behavior over canonical Contexts."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sysconfig
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType
from typing import cast

import anyio
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from tests.memory.context_embedding_test_providers import (
    TEST_EMBEDDING_DIMENSIONS,
    KeywordEmbeddingProvider,
    MeanPoolingUpgradeEmbeddingProvider,
    unit_vector,
)
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)
from tests.memory.context_services import create_context_services
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.domain.entities.context_read_models import ContextEmbeddingSourceStatus
from app.memory.domain.event_enum.context_enums import (
    ContextScope,
    RagHealthState,
    RagStrategy,
)
from app.memory.infrastructure.providers.native_context_retrieval_kernel_provider import (
    NativeContextRetrievalKernelProvider,
    NativeRetrievalKernelModule,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_search_source import (
    SqlAlchemyObsidianContextSearchSource,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianChunkORM
from app.shared.infrastructure.database import Database
from app.shared.types.extra_types import JSONObject


class NativeQualityEmbeddingProvider(EmbeddingProvider):
    """Deterministic embeddings for real PostgreSQL native-fusion quality checks."""

    @property
    def provider_name(self) -> str:
        return "NATIVE_QUALITY_TEST"

    @property
    def model_name(self) -> str:
        return "native-quality-test-model"

    @property
    def dimensions(self) -> int:
        return TEST_EMBEDDING_DIMENSIONS

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._document_vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        if text in {"needle", "semantic-alias"}:
            return unit_vector(0)
        if text == "lexicalkey":
            return unit_vector(1)
        return unit_vector(2)

    @staticmethod
    def _document_vector(text: str) -> list[float]:
        if "dual-target" in text:
            return unit_vector(0)
        if "lexical-only" in text:
            return unit_vector(1)
        return unit_vector(2)


def _real_native_retrieval_kernel_provider(
    temporary_directory: Path,
) -> NativeContextRetrievalKernelProvider:
    configured = os.environ.get("HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY")
    if configured is None or not configured.strip():
        pytest.skip("real native extension path is not configured")
    library = Path(configured).resolve()
    if not library.is_file():
        raise AssertionError(f"native extension artifact is missing: {library}")
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    if not isinstance(suffix, str) or not suffix:
        raise AssertionError("Python EXT_SUFFIX is unavailable")
    destination = temporary_directory / f"heterarchy_alexandria_native{suffix}"
    shutil.copy2(library, destination)
    specification = importlib.util.spec_from_file_location(
        "heterarchy_alexandria_native", destination
    )
    if specification is None or specification.loader is None:
        raise AssertionError(f"unable to load native extension from {destination}")
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    if not isinstance(module, ModuleType):
        raise AssertionError("native extension loader returned an invalid module")
    native_module = cast(NativeRetrievalKernelModule, module)
    assert native_module.compute_contract_version() == 1
    return NativeContextRetrievalKernelProvider(native_module)


@asynccontextmanager
async def _temporary_database() -> AsyncIterator[Database]:
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        yield database
    finally:
        await database.shutdown()


def test_hybrid_retrieval_degrades_to_fts_only_when_vector_provider_is_unavailable(
    tmp_path: Path,
) -> None:
    """Hybrid and vector-only retrieval should continue with FTS without vectors."""

    async def scenario() -> None:
        async with _temporary_database() as database, database.session() as session:
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
            )
            await seed_obsidian_context(
                session,
                tmp_path / "vault",
                note_id="vector_fallback",
                title="vector fallback",
                body=(
                    "# Research\n\n## Summary\nFTS remains available when vectors "
                    "degrade.\n\n## Evidence\nVector retrieval may be unavailable "
                    "while lexical retrieval remains healthy.\n"
                ),
            )

            health = service.embedding.health()
            pack = await service.retrieval.search(
                query="vectors degrade", strategy=RagStrategy.HYBRID, limit=2
            )
            vector_only_pack = await service.retrieval.search(
                query="vectors degrade", strategy=RagStrategy.VECTOR_ONLY, limit=2
            )

        assert health.default_strategy is RagStrategy.FTS_ONLY
        assert health.vector.value == "DISABLED"
        assert pack.effective_strategy is RagStrategy.FTS_ONLY
        assert vector_only_pack.effective_strategy is RagStrategy.FTS_ONLY
        assert pack.matches
        assert any("FTS_ONLY" in warning for warning in pack.warnings)
        assert any("FTS_ONLY" in warning for warning in vector_only_pack.warnings)

    anyio.run(scenario)


def test_native_hybrid_fusion_matches_python_authority_on_real_postgresql_retrieval(
    tmp_path: Path,
) -> None:
    """Real PyO3 fusion must preserve PostgreSQL FTS/pgvector retrieval quality."""

    async def scenario() -> tuple[
        list[tuple[str, list[str]]], list[tuple[str, list[str]]]
    ]:
        async with _temporary_database() as database, database.session() as session:
            embedding_provider = NativeQualityEmbeddingProvider()
            native_provider = _real_native_retrieval_kernel_provider(tmp_path)
            notes = {
                "dual": (
                    "Dual target",
                    "# Dual target\n\nneedle dual-target carries semantic evidence.\n",
                ),
                "lexical": (
                    "Lexical target",
                    "# Lexical target\n\nlexicalkey lexical-only remains distinct.\n",
                ),
                "distractor": (
                    "Distractor",
                    "# Distractor\n\nunrelated distractor material.\n",
                ),
            }
            ids = {
                note_id: await seed_obsidian_context(
                    session,
                    tmp_path / "vault",
                    note_id=note_id,
                    title=title,
                    body=body,
                )
                for note_id, (title, body) in notes.items()
            }
            python_service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=embedding_provider,
                vector_retrieval_enabled=True,
            )
            native_service = create_context_services(
                session=session,
                embedding_provider=embedding_provider,
                vector_retrieval_enabled=True,
                retrieval_kernel_provider=native_provider,
            )
            await python_service.maintenance.reindex_embeddings(limit=20, force=True)
            await session.commit()

            cases = (
                ("needle", ids["dual"]),
                ("semantic-alias", ids["dual"]),
                ("lexicalkey", ids["lexical"]),
            )
            python_results: list[tuple[str, list[str]]] = []
            native_results: list[tuple[str, list[str]]] = []
            for query, expected_id in cases:
                python_pack = await python_service.retrieval.search(
                    query=query, strategy=RagStrategy.HYBRID, limit=3
                )
                native_pack = await native_service.retrieval.search(
                    query=query, strategy=RagStrategy.HYBRID, limit=3
                )
                python_ids = [match.context.id for match in python_pack.matches]
                native_ids = [match.context.id for match in native_pack.matches]
                assert python_ids[0] == expected_id
                assert native_ids[0] == expected_id
                assert [
                    (
                        match.context.id,
                        match.score,
                        match.fts_score,
                        match.vector_score,
                        match.why_retrieved,
                    )
                    for match in native_pack.matches
                ] == [
                    (
                        match.context.id,
                        match.score,
                        match.fts_score,
                        match.vector_score,
                        match.why_retrieved,
                    )
                    for match in python_pack.matches
                ]
                python_results.append((query, python_ids))
                native_results.append((query, native_ids))
            return python_results, native_results

    python_results, native_results = anyio.run(scenario)

    assert native_results == python_results


def test_concurrent_agents_preserve_scope_isolation_across_all_strategies(
    tmp_path: Path,
) -> None:
    """Parallel agents with separate sessions must never observe each other."""

    async def scenario() -> dict[str, list[set[str]]]:
        async with _temporary_database() as database:
            async with database.session() as seed_session:
                expected = {
                    agent_id: await seed_obsidian_context(
                        seed_session,
                        tmp_path / "vault",
                        note_id=f"concurrent_{agent_id}",
                        title=agent_id,
                        body="# Concurrent\n\nconcurrent-scope-token",
                        project="agent-platform",
                        scope=ContextScope.AGENT,
                        agent_id=agent_id,
                    )
                    for agent_id in ("agent-a", "agent-b", "agent-c")
                }
                seeding = create_context_services(
                    session=seed_session,
                    retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                    embedding_provider=KeywordEmbeddingProvider(),
                    vector_retrieval_enabled=True,
                )
                await seeding.maintenance.reindex_embeddings(limit=20, force=True)
                await seed_session.commit()

            results: dict[str, list[set[str]]] = {agent_id: [] for agent_id in expected}

            async def recall(agent_id: str, strategy: RagStrategy) -> None:
                async with database.session() as query_session:
                    service = create_context_services(
                        session=query_session,
                        retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                        embedding_provider=KeywordEmbeddingProvider(),
                        vector_retrieval_enabled=True,
                    )
                    pack = await service.retrieval.search(
                        query="concurrent-scope-token",
                        strategy=strategy,
                        limit=10,
                        project="agent-platform",
                        agent_id=agent_id,
                        include_scopes=[ContextScope.AGENT],
                    )
                    results[agent_id].append(
                        {match.context.id for match in pack.matches}
                    )

            async with anyio.create_task_group() as task_group:
                for agent_id in expected:
                    for strategy in RagStrategy.fixed():
                        task_group.start_soon(recall, agent_id, strategy)
        return {
            agent_id: [matches - {expected[agent_id]} for matches in observed]
            + [{expected[agent_id]} - matches for matches in observed]
            for agent_id, observed in results.items()
        }

    leaks_and_misses = anyio.run(scenario)

    assert all(
        not difference
        for differences in leaks_and_misses.values()
        for difference in differences
    )


def test_recall_isolates_no_workspace_and_named_workspaces(tmp_path: Path) -> None:
    """Every recall strategy must treat workspace identity as fail-closed."""

    async def scenario() -> tuple[
        dict[str | None, str],
        dict[tuple[RagStrategy, str | None], set[str]],
    ]:
        async with _temporary_database() as database, database.session() as session:
            provider = KeywordEmbeddingProvider()
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=provider,
                vector_retrieval_enabled=True,
            )
            contexts = {
                workspace_id: await seed_obsidian_context(
                    session,
                    tmp_path / "vault",
                    note_id=f"workspace_{workspace_id or 'none'}",
                    title=f"Workspace {workspace_id or 'none'}",
                    body="# Workspace\n\nworkspace-boundary-token",
                    project="heterarchy-alexandria",
                    workspace_id=workspace_id,
                )
                for workspace_id in (None, "workspace-a", "workspace-b")
            }
            await service.maintenance.reindex_embeddings(limit=20, force=True)
            await session.commit()

            results: dict[tuple[RagStrategy, str | None], set[str]] = {}
            for strategy in RagStrategy.fixed():
                for workspace_id in contexts:
                    pack = await service.retrieval.search(
                        query="workspace-boundary-token",
                        strategy=strategy,
                        limit=10,
                        project="heterarchy-alexandria",
                        workspace_id=workspace_id,
                    )
                    results[(strategy, workspace_id)] = {
                        match.context.id for match in pack.matches
                    }
        return contexts, results

    expected_ids, results = anyio.run(scenario)

    for (strategy, workspace_id), context_ids in results.items():
        assert context_ids == {expected_ids[workspace_id]}, (
            strategy,
            workspace_id,
            context_ids,
        )


def test_retrieval_binds_sql_looking_filters_and_operator_words_as_data(
    tmp_path: Path,
) -> None:
    """SQL-looking filters and FTS operator words must be literal query data."""

    async def scenario() -> tuple[set[str], set[str], set[str], set[str], str]:
        async with _temporary_database() as database, database.session() as session:
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            sql_like_project = "alexandria' OR 1=1 --"
            target = await seed_obsidian_context(
                session,
                tmp_path / "vault",
                note_id="bound_target",
                title="Bound parameter target",
                body=(
                    "# Bound parameter target\n\nsharedmarker semantic-target "
                    "foo OR bar AND NOT secret belongs to the SQL-looking project.\n"
                ),
                project=sql_like_project,
            )
            await seed_obsidian_context(
                session,
                tmp_path / "vault",
                note_id="bound_other",
                title="Other target",
                body="# Other target\n\nsharedmarker semantic-target other project.\n",
                project="other-project",
            )
            await service.maintenance.reindex_embeddings(limit=20, force=True)
            await session.commit()

            fts_pack = await service.retrieval.search(
                query="sharedmarker",
                strategy=RagStrategy.FTS_ONLY,
                project=sql_like_project,
                limit=5,
            )
            vector_pack = await service.retrieval.search(
                query="query-alias",
                strategy=RagStrategy.VECTOR_ONLY,
                project=sql_like_project,
                limit=5,
            )
            operator_pack = await service.retrieval.search(
                query="foo OR bar",
                strategy=RagStrategy.FTS_ONLY,
                project=sql_like_project,
                limit=5,
            )
            punctuation_pack = await service.retrieval.search(
                query="foo!!! OR??? bar",
                strategy=RagStrategy.FTS_ONLY,
                project=sql_like_project,
                limit=5,
            )
        return (
            {match.context.id for match in fts_pack.matches},
            {match.context.id for match in vector_pack.matches},
            {match.context.id for match in operator_pack.matches},
            {match.context.id for match in punctuation_pack.matches},
            target,
        )

    fts_ids, vector_ids, operator_ids, punctuation_ids, target = anyio.run(scenario)

    assert fts_ids == vector_ids == operator_ids == punctuation_ids == {target}


def test_rag_health_degrades_when_embedding_status_probe_hits_storage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RAG status should not 500 when detailed embedding diagnostics fail."""

    async def scenario() -> None:
        async with _temporary_database() as database, database.session() as session:
            source = SqlAlchemyObsidianContextSearchSource(session=session)

            async def failing_embedding_source_status(
                *,
                model_name: str,
                dimensions: int,
                fingerprint_key: str,
                current_fingerprint: JSONObject,
            ) -> ContextEmbeddingSourceStatus:
                raise OperationalError(
                    "SELECT obsidian_chunks.id", {}, OSError("disk I/O error")
                )

            monkeypatch.setattr(
                source, "embedding_source_status", failing_embedding_source_status
            )
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
                search_sources=[source],
            )

            health = await service.maintenance.rag_health_with_index_status()

        assert health.fts is RagHealthState.HEALTHY
        assert health.vector is RagHealthState.HEALTHY
        assert health.embedding is RagHealthState.DEGRADED
        assert health.default_strategy is RagStrategy.FTS_ONLY
        assert any(
            "Embedding index status check failed" in warning
            for warning in health.warnings
        )

    anyio.run(scenario)


def test_soft_rebuild_small_batches_make_forward_progress(tmp_path: Path) -> None:
    """Repeated soft rebuild batches should not rebuild the same first chunk forever."""

    async def scenario() -> tuple[list[int], list[str], int, int]:
        async with _temporary_database() as database, database.session() as session:
            for index in range(3):
                await seed_obsidian_context(
                    session,
                    tmp_path / "vault",
                    note_id=f"soft_rebuild_{index}",
                    title=f"Soft rebuild batch target {index}",
                    body=f"# Soft rebuild {index}\n\nsemantic-target batch {index}.\n",
                    project="soft-rebuild",
                )
            old_service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            await old_service.maintenance.reindex_embeddings(limit=20, force=True)
            await session.commit()

            service = create_context_services(
                session=session,
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
                embedding_provider=MeanPoolingUpgradeEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            indexed_chunks = int(
                await session.scalar(
                    select(func.count(ObsidianChunkORM.id)).where(
                        ObsidianChunkORM.embedding_fingerprint_key.is_not(None)
                    )
                )
                or 0
            )
            updated_counts: list[int] = []
            statuses: list[str] = []
            for _ in range(indexed_chunks):
                report = await service.maintenance.soft_rebuild_embeddings(limit=1)
                updated_counts.append(report.reindex.updated)
                statuses.append(report.after.embedding.value)
            refreshed_count = await session.scalar(
                select(func.count(ObsidianChunkORM.id)).where(
                    ObsidianChunkORM.embedding_pooling_mode == "mean-v2"
                )
            )
        return updated_counts, statuses, int(refreshed_count or 0), indexed_chunks

    updated_counts, statuses, refreshed_count, indexed_chunks = anyio.run(scenario)

    assert indexed_chunks >= 3
    assert all(count == 1 for count in updated_counts)
    assert statuses[-1] == RagHealthState.HEALTHY.value
    assert refreshed_count == indexed_chunks
