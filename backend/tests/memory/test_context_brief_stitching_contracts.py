"""Deterministic contract tests for Context Brief ledger, stitching, and retrieval SQL."""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import anyio
import pytest
from sqlalchemy import delete, select, update
from tests.memory.context_embedding_test_providers import (
    TEST_EMBEDDING_DIMENSIONS,
    unit_vector,
)
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)
from tests.memory.context_services import create_context_services
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_search_executor import (
    ContextSearchExecutor,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.context_brief import build_context_brief
from app.memory.application.retrieval.context_brief_markdown import BudgetedMarkdown
from app.memory.domain.contracts.context_contracts import ContextChunkEmbeddingUpdate
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextRecallFilter,
    ContextVectorRecall,
    ScopeIdentity,
    validated_scope_identity,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextEmbeddingSourceStatus,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextBriefDeliveryStatus,
    ContextBriefOmissionReason,
    ContextContentFormat,
    ContextImportance,
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    ContextSourceType,
    ContextStorageStatus,
    RagHealthState,
    RagStrategy,
)
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    ContextStitchCandidateInput,
    ContextStitchCandidatePlan,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.domain.repositories.contexts.context_sibling_chunk_reader import (
    ContextChunkNeighbors,
    IContextSiblingChunkReader,
)
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    ContextGraphCandidateExpansionResult,
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    ContextGraphEnrichmentResult,
    IContextGraphSignalProvider,
)
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.memory.infrastructure.repositories.contexts.embeddings.obsidian_context_embedding_store import (
    ObsidianContextEmbeddingStore,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_query_store import (
    ObsidianContextQueryStore,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_sibling_chunk_reader import (
    ObsidianContextSiblingChunkReader,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
    ObsidianGraphProjectionEdge,
    ObsidianGraphProjectionNode,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianRelationType,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.infrastructure.graph import (
    native_obsidian_graph_projection_reads as graph_reads_module,
)
from app.obsidian.infrastructure.graph import (
    postgresql_obsidian_graph_projection_repository as repo_module,
)
from app.obsidian.infrastructure.graph.postgresql_obsidian_graph_projection_repository import (
    create_postgresql_obsidian_graph_projection_repositories,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianChunkORM
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)
from app.shared.exceptions.memory_context_exceptions import (
    MemoryContextBriefBudgetError,
)
from app.shared.infrastructure.database import Database
from app.shared.infrastructure.postgres_fts_relevance import (
    postgres_fts_rank_to_score,
)
from app.shared.types.extra_types import JSONObject

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _project_scope(project: str) -> ScopeIdentity:
    return validated_scope_identity(
        include_scopes=(ContextScope.PROJECT,),
        project=project,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
    )


@asynccontextmanager
async def _database() -> AsyncIterator[Database]:
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        yield database
    finally:
        await database.shutdown()


def _brief_match(
    context_id: str,
    *,
    title: str | None = None,
    content: str = "## Goal\nDeterministic contract evidence.",
    score: float = 0.5,
    content_hash: str | None = None,
    metadata: ContextMetadataPayload | None = None,
) -> ContextSearchMatch:
    context_metadata = ContextMetadataPayload(canonical_context_id=context_id)
    if metadata is not None:
        context_metadata.update(metadata)
    context = ContextRecord(
        id=context_id,
        kind=ContextKind.HANDOFF,
        title=title or f"Title {context_id}",
        summary="contract summary",
        content=content,
        content_format=ContextContentFormat.MARKDOWN,
        project="alexandria",
        scope=ContextScope.PROJECT,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        visibility=ContextScope.PROJECT,
        source_agent="test",
        source_type=ContextSourceType.AGENT,
        importance=ContextImportance.HIGH,
        tags=(),
        status=ContextStorageStatus.SAVED,
        quality_score=100,
        warnings=(),
        restore_prompt=None,
        context_metadata=context_metadata,
        created_at=NOW,
        updated_at=NOW,
        last_accessed_at=None,
        expires_at=None,
        archived_at=None,
        access_count=0,
        is_archived=False,
    )
    chunk = ContextChunkRecord(
        id=f"chunk-{context_id}-0",
        context_id=context_id,
        chunk_index=0,
        heading="Goal",
        content=content,
        token_count=max(1, len(content.split())),
        content_hash=content_hash or f"hash-{context_id}-0",
        chunk_metadata=ContextMetadataPayload(),
        created_at=NOW,
    )
    return ContextSearchMatch(
        context=context,
        chunk=chunk,
        score=score,
        fts_score=score,
        vector_score=None,
        why_retrieved="test evidence",
    )


class _StubSearchSource(IContextSearchSource):
    def __init__(self, matches: Sequence[ContextSearchMatch]) -> None:
        self._matches = list(matches)
        self.fts_limits: list[int] = []

    async def search_fts(self, recall: ContextFtsRecall) -> list[ContextSearchMatch]:
        self.fts_limits.append(recall.recall_filter.limit)
        return self._matches[: recall.recall_filter.limit]

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        del recall
        return []

    async def chunks_missing_embeddings(
        self,
        *,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
        limit: int,
        force: bool = False,
        note_ids: Sequence[str] | None = None,
    ) -> list[ContextChunkRecord]:
        del model_name, dimensions, fingerprint_key, limit, force, note_ids
        return []

    async def update_chunk_embeddings(
        self, updates: Sequence[ContextChunkEmbeddingUpdate]
    ) -> int:
        del updates
        return 0

    async def embedding_index_status(
        self,
        *,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
    ) -> RagHealthState:
        del model_name, dimensions, fingerprint_key
        return RagHealthState.HEALTHY

    async def embedding_source_status(
        self,
        *,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
        current_fingerprint: JSONObject,
    ) -> ContextEmbeddingSourceStatus:
        del model_name, dimensions, fingerprint_key, current_fingerprint
        raise AssertionError("unused")


def test_c1_d2_brief_zero_section_rollback_prevents_ghost_headers_and_dangling_entries() -> (
    None
):
    query = "ledger"
    first = _brief_match(
        "ctx-1",
        title="First",
        content="## Goal\n" + ("a" * 120),
        content_hash=hashlib.sha256(b"ctx-1").hexdigest(),
    )
    second = _brief_match(
        "ctx-2",
        title="Second",
        content="## Goal\n" + ("b" * 120),
        content_hash=hashlib.sha256(b"ctx-2").hexdigest(),
    )

    probe = BudgetedMarkdown(10_000)
    for line in (
        "# Alexandria Context Brief",
        "",
        f"Query: {query}",
        "",
        "## Entries",
        "### 1. First",
        "- context_id: ctx-1",
        "- delivery_status: new",
        f"- content_hash: partial:{'0' * 64}",
        "- score: 0.5000",
        "",
    ):
        probe.append(line)
    header_only_budget = len(probe.render().encode("utf-8")) + 5

    with pytest.raises(MemoryContextBriefBudgetError):
        build_context_brief(
            query=query,
            matches=[first],
            byte_budget=header_only_budget,
        )

    full_first = build_context_brief(query=query, matches=[first], byte_budget=10_000)
    second_header_lines = (
        "### 2. Second",
        "- context_id: ctx-2",
        "- delivery_status: new",
        f"- content_hash: partial:{'0' * 64}",
        "- score: 0.5000",
        "",
    )
    second_header_cost = sum(
        len(line.encode("utf-8")) + 1 for line in second_header_lines
    )
    two_entry_tight_budget = full_first["total_bytes"] + second_header_cost + 5

    payload = build_context_brief(
        query=query,
        matches=[first, second],
        byte_budget=two_entry_tight_budget,
    )
    entries_section = payload["context_brief"].split("## Omitted", maxsplit=1)[0]
    assert [entry["context_id"] for entry in payload["entries"]] == ["ctx-1"]
    assert "### 2." not in payload["context_brief"]
    assert "ctx-2" not in entries_section
    assert payload["total_bytes"] == len(payload["context_brief"].encode("utf-8"))
    assert payload["total_bytes"] <= two_entry_tight_budget
    assert any(
        omission["context_id"] == "ctx-2"
        and omission["reason"] == ContextBriefOmissionReason.BYTE_BUDGET
        and omission["heading"] is None
        for omission in payload["omitted"]
    )

    empty_body = _brief_match("ctx-empty", content="   \n  ")
    with pytest.raises(MemoryContextBriefBudgetError):
        build_context_brief(query=query, matches=[empty_body], byte_budget=2_000)


def test_c1_d2_brief_partial_hash_and_edit_cycle_reversion() -> None:
    match = _brief_match(
        "ctx-partial",
        title="Long Handoff",
        content="## Goal\n" + ("g" * 700) + "\n\n## Constraints\nStay byte-exact.",
        content_hash="h1-full-hash",
    )

    partial_brief = build_context_brief(
        query="partial check",
        matches=[match],
        byte_budget=420,
    )
    assert len(partial_brief["entries"]) == 1
    partial_entry = partial_brief["entries"][0]
    partial_hash = partial_entry["content_hash"]
    assert partial_hash.startswith("partial:")
    hex_digest = partial_hash.removeprefix("partial:")
    assert len(hex_digest) == 64
    int(hex_digest, 16)
    assert f"- content_hash: {partial_hash}" in partial_brief["context_brief"]

    full_after_partial = build_context_brief(
        query="partial check",
        matches=[match],
        byte_budget=4_000,
        previously_delivered=[("ctx-partial", partial_hash)],
    )
    assert full_after_partial["already_delivered"] == []
    assert len(full_after_partial["entries"]) == 1
    assert (
        full_after_partial["entries"][0]["delivery_status"]
        == ContextBriefDeliveryStatus.CHANGED
    )
    assert full_after_partial["entries"][0]["content_hash"] == "h1-full-hash"

    reverted = build_context_brief(
        query="cycle check",
        matches=[match],
        byte_budget=4_000,
        previously_delivered=[
            ("ctx-partial", "h1-full-hash"),
            ("ctx-partial", "h2-edited-hash"),
        ],
    )
    assert reverted["already_delivered"] == []
    assert len(reverted["entries"]) == 1
    assert (
        reverted["entries"][0]["delivery_status"] == ContextBriefDeliveryStatus.CHANGED
    )
    assert reverted["entries"][0]["content_hash"] == "h1-full-hash"


def test_d3_context_brief_filters_superseded_expired_future_valid_from_and_overfetches() -> (
    None
):
    superseded = _brief_match(
        "ctx-superseded",
        score=0.95,
        metadata={
            "recorded_at": "2025-01-01T00:00:00Z",
            "valid_from": "2025-01-01T00:00:00Z",
            "superseded_by_context_id": "ctx-current-1",
        },
    )
    expired = _brief_match(
        "ctx-expired",
        score=0.90,
        metadata={
            "recorded_at": "2025-01-01T00:00:00Z",
            "valid_from": "2025-01-01T00:00:00Z",
            "valid_to": "2025-06-01T00:00:00Z",
        },
    )
    future_valid_from = _brief_match(
        "ctx-future",
        score=0.85,
        metadata={
            "recorded_at": "2026-01-01T00:00:00Z",
            "valid_from": "2099-01-01T00:00:00Z",
        },
    )
    current_1 = _brief_match(
        "ctx-current-1",
        score=0.80,
        metadata={
            "recorded_at": "2026-01-01T00:00:00Z",
            "valid_from": "2026-01-01T00:00:00Z",
        },
    )
    current_2 = _brief_match(
        "ctx-current-2",
        score=0.75,
    )

    source = _StubSearchSource(
        [superseded, expired, future_valid_from, current_1, current_2]
    )
    kernel = TestContextRetrievalKernelProvider()
    embedding = ContextEmbeddingService(
        provider=None,
        vector_retrieval_enabled=False,
        search_sources=[source],
        retrieval_kernel_provider=kernel,
    )
    service = ContextSearchService(
        search_sources=[source],
        embedding_service=embedding,
        retrieval_kernel_provider=kernel,
    )

    async def scenario() -> tuple[list[str], list[str]]:
        default_brief = await service.context_brief(
            query="temporal brief",
            strategy=RagStrategy.FTS_ONLY,
            limit=2,
            project="alexandria",
        )
        explicit_brief = await service.context_brief(
            query="temporal brief",
            strategy=RagStrategy.FTS_ONLY,
            limit=5,
            project="alexandria",
            include_lifecycle_statuses=[ContextRecallLifecycleStatus.SUPERSEDED],
        )
        return (
            [entry["context_id"] for entry in default_brief["entries"]],
            [entry["context_id"] for entry in explicit_brief["entries"]],
        )

    default_ids, explicit_ids = anyio.run(scenario)
    assert source.fts_limits == [2, 6, 5]
    assert default_ids == ["ctx-current-1", "ctx-current-2"]
    assert "ctx-superseded" in explicit_ids
    assert "ctx-expired" in explicit_ids
    assert "ctx-future" in explicit_ids


def test_context_brief_skips_redundant_context_pack_rendering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """context_brief must skip intermediate ContextPack markdown rendering while search/recall keep it."""
    import app.memory.application.contexts.records.context_search_executor as executor_mod
    import app.memory.application.retrieval.temporal.memory_temporal_recall_service as temporal_mod

    pack_render_calls = 0
    real_executor_pack = executor_mod.build_context_pack

    def counting_build_context_pack(
        query: str,
        matches: Sequence[ContextSearchMatch],
    ) -> str:
        nonlocal pack_render_calls
        pack_render_calls += 1
        return real_executor_pack(query=query, matches=list(matches))

    monkeypatch.setattr(executor_mod, "build_context_pack", counting_build_context_pack)
    monkeypatch.setattr(temporal_mod, "build_context_pack", counting_build_context_pack)

    superseded = _brief_match(
        "ctx-superseded",
        score=0.95,
        metadata={"superseded_by_context_id": "ctx-current-1"},
    )
    current_1 = _brief_match("ctx-current-1", score=0.80)
    current_2 = _brief_match("ctx-current-2", score=0.75)
    source = _StubSearchSource([superseded, current_1, current_2])
    kernel = TestContextRetrievalKernelProvider()
    embedding = ContextEmbeddingService(
        provider=None,
        vector_retrieval_enabled=False,
        search_sources=[source],
        retrieval_kernel_provider=kernel,
    )
    service = ContextSearchService(
        search_sources=[source],
        embedding_service=embedding,
        retrieval_kernel_provider=kernel,
    )

    async def scenario() -> tuple[list[str], str]:
        brief = await service.context_brief(
            query="temporal brief",
            strategy=RagStrategy.FTS_ONLY,
            limit=2,
            project="alexandria",
        )
        assert pack_render_calls == 0
        pack = await service.search(
            query="temporal brief",
            strategy=RagStrategy.FTS_ONLY,
            limit=2,
            project="alexandria",
        )
        return (
            [entry["context_id"] for entry in brief["entries"]],
            pack.context_pack,
        )

    brief_ids, rendered_pack = anyio.run(scenario)
    assert brief_ids == ["ctx-current-1", "ctx-current-2"]
    assert pack_render_calls == 1
    assert rendered_pack != ""


class _RaisingGraphExpansion(IContextGraphCandidateExpansionProvider):
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def expand(
        self,
        query: str,
        matches: list[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
        limit: int,
        graph_depth: int,
    ) -> ContextGraphCandidateExpansionResult:
        del query, matches, recall_filter, limit, graph_depth
        raise self._exc


class _RaisingGraphSignals(IContextGraphSignalProvider):
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def enrich(
        self, matches: list[ContextSearchMatch]
    ) -> ContextGraphEnrichmentResult:
        del matches
        raise self._exc


class _RaisingSiblingReader(IContextSiblingChunkReader):
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def fetch_sibling_chunks(
        self,
        matches: Sequence[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
    ) -> dict[str, ContextChunkNeighbors]:
        del matches, recall_filter
        raise self._exc


def test_c6_search_and_brief_session_rollback_on_recoverable_failures() -> None:
    async def scenario() -> None:
        rollbacks = 0

        async def rollback() -> None:
            nonlocal rollbacks
            rollbacks += 1

        seed_match = _brief_match("ctx-seed")
        source = _StubSearchSource([seed_match])
        kernel = TestContextRetrievalKernelProvider()
        embedding = ContextEmbeddingService(
            provider=None,
            vector_retrieval_enabled=False,
            search_sources=[source],
            retrieval_kernel_provider=kernel,
        )
        executor_db = ContextSearchExecutor(
            search_sources=[source],
            embedding_service=embedding,
            retrieval_kernel_provider=kernel,
            graph_candidate_expansion_provider=_RaisingGraphExpansion(
                RuntimeError("expand db err")
            ),
            graph_signal_provider=_RaisingGraphSignals(RuntimeError("enrich db err")),
            session_rollback=rollback,
        )
        exec_pack = await executor_db.execute(
            query="이 기억은 무엇과 관련되어 있고 어떤 관계가 있나?",
            strategy=RagStrategy.AUTO,
            limit=3,
            project="alexandria",
            kind=None,
            include_scopes=[ContextScope.PROJECT],
            workspace_id=None,
            agent_id=None,
            user_id=None,
            session_id=None,
            include_lifecycle_statuses=None,
            prefer_memory_functions=None,
        )
        assert [match.context.id for match in exec_pack.matches] == ["ctx-seed"]
        assert any("GRAPH_EXPANSION_UNAVAILABLE" in w for w in exec_pack.warnings)
        assert any("GRAPH_CONTEXT_UNAVAILABLE" in w for w in exec_pack.warnings)
        assert rollbacks == 2

        executor_cancel_expand = ContextSearchExecutor(
            search_sources=[source],
            embedding_service=embedding,
            retrieval_kernel_provider=kernel,
            graph_candidate_expansion_provider=_RaisingGraphExpansion(
                asyncio.CancelledError()
            ),
            session_rollback=rollback,
        )
        with pytest.raises(asyncio.CancelledError):
            await executor_cancel_expand.execute(
                query="이 기억은 무엇과 관련되어 있고 어떤 관계가 있나?",
                strategy=RagStrategy.AUTO,
                limit=3,
                project="alexandria",
                kind=None,
                include_scopes=[ContextScope.PROJECT],
                workspace_id=None,
                agent_id=None,
                user_id=None,
                session_id=None,
                include_lifecycle_statuses=None,
                prefer_memory_functions=None,
            )
        executor_cancel_enrich = ContextSearchExecutor(
            search_sources=[source],
            embedding_service=embedding,
            retrieval_kernel_provider=kernel,
            graph_signal_provider=_RaisingGraphSignals(asyncio.CancelledError()),
            session_rollback=rollback,
        )
        with pytest.raises(asyncio.CancelledError):
            await executor_cancel_enrich.execute(
                query="이 기억은 무엇과 관련되어 있고 어떤 관계가 있나?",
                strategy=RagStrategy.AUTO,
                limit=3,
                project="alexandria",
                kind=None,
                include_scopes=[ContextScope.PROJECT],
                workspace_id=None,
                agent_id=None,
                user_id=None,
                session_id=None,
                include_lifecycle_statuses=None,
                prefer_memory_functions=None,
            )
        assert rollbacks == 2

        brief_service_db = ContextSearchService(
            search_sources=[source],
            embedding_service=embedding,
            retrieval_kernel_provider=kernel,
            sibling_chunk_reader=_RaisingSiblingReader(RuntimeError("sibling db err")),
            session_rollback=rollback,
        )
        brief_payload = await brief_service_db.context_brief(
            query="seed check",
            strategy=RagStrategy.FTS_ONLY,
            limit=2,
            project="alexandria",
        )
        assert [entry["context_id"] for entry in brief_payload["entries"]] == [
            "ctx-seed"
        ]
        assert rollbacks == 3

        brief_service_cancel = ContextSearchService(
            search_sources=[source],
            embedding_service=embedding,
            retrieval_kernel_provider=kernel,
            sibling_chunk_reader=_RaisingSiblingReader(asyncio.CancelledError()),
            session_rollback=rollback,
        )
        with pytest.raises(asyncio.CancelledError):
            await brief_service_cancel.context_brief(
                query="seed check",
                strategy=RagStrategy.FTS_ONLY,
                limit=2,
                project="alexandria",
            )
        assert rollbacks == 3

    anyio.run(scenario)


def test_d5_real_postgres_original_query_exact_boost_and_alias_reason(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[
        list[ContextSearchMatch],
        list[ContextSearchMatch],
        list[ContextSearchMatch],
    ]:
        vault = tmp_path / "vault"
        async with _database() as database, database.session() as session:
            await seed_obsidian_context(
                session,
                vault,
                note_id="exact_target",
                title="alpha beta",
                body="# alpha beta\n\nalpha beta gamma delta epsilon zeta details.",
                project="d5-proj",
                scope=ContextScope.PROJECT,
                extra_frontmatter={"aliases": ["gamma delta"]},
            )
            await seed_obsidian_context(
                session,
                vault,
                note_id="plain_peer",
                title="unrelated document heading",
                body="# Plain\n\nalpha beta gamma delta epsilon zeta details.",
                project="d5-proj",
                scope=ContextScope.PROJECT,
            )

            recall_filter = ContextRecallFilter(
                limit=5,
                kind=None,
                scope_identity=_project_scope("d5-proj"),
                lifecycle_statuses=None,
            )
            store = ObsidianContextQueryStore(session=session)

            fts_sql = build_obsidian_fts_query(
                "alpha beta",
                limit=5,
                original_query_text="alpha beta epsilon zeta",
            )
            assert fts_sql is not None
            assert fts_sql.parameters["exact_title"] == "alpha beta epsilon zeta"
            assert fts_sql.parameters["exact_alias"] == "alpha beta epsilon zeta"

            reduced_title_matches = await store.search_fts(
                ContextFtsRecall(
                    query="alpha beta",
                    original_query="alpha beta epsilon zeta",
                    recall_filter=recall_filter,
                )
            )
            reduced_alias_matches = await store.search_fts(
                ContextFtsRecall(
                    query="gamma delta",
                    original_query="gamma delta epsilon zeta",
                    recall_filter=recall_filter,
                )
            )
            full_alias_matches = await store.search_fts(
                ContextFtsRecall(
                    query="gamma",
                    original_query="gamma delta",
                    recall_filter=recall_filter,
                )
            )
            return reduced_title_matches, reduced_alias_matches, full_alias_matches

    reduced_title, reduced_alias, full_alias = anyio.run(scenario)
    boosted_score_floor = postgres_fts_rank_to_score(1.0)

    target_reduced_title = next(
        m for m in reduced_title if m.context.id == "obsidian:exact_target"
    )
    assert target_reduced_title.fts_score is not None
    assert target_reduced_title.fts_score < boosted_score_floor
    assert "Matched declared Obsidian alias" not in target_reduced_title.why_retrieved

    target_reduced_alias = next(
        m for m in reduced_alias if m.context.id == "obsidian:exact_target"
    )
    assert target_reduced_alias.fts_score is not None
    assert target_reduced_alias.fts_score < boosted_score_floor
    assert "Matched declared Obsidian alias" not in target_reduced_alias.why_retrieved

    target_full_alias = next(
        m for m in full_alias if m.context.id == "obsidian:exact_target"
    )
    assert target_full_alias.fts_score is not None
    assert target_full_alias.fts_score >= boosted_score_floor
    assert "Matched declared Obsidian alias" in target_full_alias.why_retrieved


def test_phase1c_real_postgres_fenced_sibling_stitching_and_concurrent_reindex(
    tmp_path: Path,
) -> None:
    native_kernel = create_native_context_retrieval_kernel_provider()
    assert native_kernel.authority == "rust"

    capped_plans = native_kernel.plan_stitched_chunks(
        [
            ContextStitchCandidateInput(
                seed_bytes=100,
                prev_bytes=80,
                next_bytes=80,
                prev_same_heading=True,
                next_same_heading=True,
            )
        ],
        byte_budget=1_000,
        record_budget=5,
        max_chunks_per_context=2,
        max_context_byte_share_pct=40,
    )
    assert capped_plans == (
        ContextStitchCandidatePlan(
            include_prev=False, include_seed=True, include_next=True
        ),
    )

    async def scenario() -> None:
        vault = tmp_path / "vault"
        generation_ts = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
        async with _database() as database, database.session() as session:
            alpha_ctx_id = await seed_obsidian_context(
                session,
                vault,
                note_id="stitch_alpha",
                title="Alpha Stitch Note",
                body="# Alpha\n\nplaceholder body",
                project="stitch-proj",
                scope=ContextScope.PROJECT,
            )
            beta_ctx_id = await seed_obsidian_context(
                session,
                vault,
                note_id="stitch_beta",
                title="Beta Stitch Note",
                body="# Beta\n\nplaceholder body",
                project="stitch-proj",
                scope=ContextScope.PROJECT,
            )

            await session.execute(
                delete(ObsidianChunkORM).where(
                    ObsidianChunkORM.note_id.in_(("stitch_alpha", "stitch_beta"))
                )
            )
            alpha_chunks = [
                ObsidianChunkORM(
                    id="alpha-c0",
                    note_id="stitch_alpha",
                    chunk_index=0,
                    heading_path="Core",
                    text="ALPHA_PREV_TOKEN " + ("p" * 233),
                    token_count=20,
                    content_hash="alpha-h0",
                    created_at=generation_ts,
                ),
                ObsidianChunkORM(
                    id="alpha-c1",
                    note_id="stitch_alpha",
                    chunk_index=1,
                    heading_path="Core",
                    text="ALPHA_SEED_TOKEN stitchmatchunique stitchmatchunique "
                    + ("s" * 267),
                    token_count=30,
                    content_hash="alpha-h1",
                    created_at=generation_ts,
                ),
                ObsidianChunkORM(
                    id="alpha-c2",
                    note_id="stitch_alpha",
                    chunk_index=2,
                    heading_path="Core",
                    text="ALPHA_NEXT_TOKEN " + ("n" * 233),
                    token_count=20,
                    content_hash="alpha-h2",
                    created_at=generation_ts,
                ),
            ]
            beta_chunks = [
                ObsidianChunkORM(
                    id="beta-c0",
                    note_id="stitch_beta",
                    chunk_index=0,
                    heading_path="BetaCore",
                    text="BETA_PREV_TOKEN " + ("q" * 284),
                    token_count=20,
                    content_hash="beta-h0",
                    created_at=generation_ts,
                ),
                ObsidianChunkORM(
                    id="beta-c1",
                    note_id="stitch_beta",
                    chunk_index=1,
                    heading_path="BetaCore",
                    text="BETA_SEED_TOKEN stitchmatchunique " + ("t" * 286),
                    token_count=30,
                    content_hash="beta-h1",
                    created_at=generation_ts,
                ),
                ObsidianChunkORM(
                    id="beta-c2",
                    note_id="stitch_beta",
                    chunk_index=2,
                    heading_path="BetaCore",
                    text="BETA_NEXT_TOKEN " + ("u" * 284),
                    token_count=20,
                    content_hash="beta-h2",
                    created_at=generation_ts,
                ),
            ]
            session.add_all([*alpha_chunks, *beta_chunks])
            await session.commit()

            services = create_context_services(
                session=session,
                retrieval_kernel_provider=native_kernel,
            )

            full_brief = await services.retrieval.context_brief(
                query="stitchmatchunique",
                strategy=RagStrategy.FTS_ONLY,
                limit=5,
                project="stitch-proj",
                byte_budget=8_000,
                record_budget=5,
            )
            alpha_entry = next(
                e for e in full_brief["entries"] if e["context_id"] == alpha_ctx_id
            )
            alpha_text = "\n".join(s["text"] for s in alpha_entry["sections"])
            assert "ALPHA_PREV_TOKEN" in alpha_text
            assert "ALPHA_SEED_TOKEN" in alpha_text
            assert "ALPHA_NEXT_TOKEN" in alpha_text
            assert (
                alpha_text.index("ALPHA_PREV_TOKEN")
                < alpha_text.index("ALPHA_SEED_TOKEN")
                < alpha_text.index("ALPHA_NEXT_TOKEN")
            )
            expected_composite_hash = hashlib.sha256(
                b"alpha-h0:alpha-h1:alpha-h2"
            ).hexdigest()
            assert alpha_entry["content_hash"] == expected_composite_hash

            budgeted_brief = await services.retrieval.context_brief(
                query="stitchmatchunique",
                strategy=RagStrategy.FTS_ONLY,
                limit=5,
                project="stitch-proj",
                byte_budget=1_500,
                record_budget=5,
            )
            assert [e["context_id"] for e in budgeted_brief["entries"]] == [
                alpha_ctx_id,
                beta_ctx_id,
            ]
            budgeted_alpha_text = "\n".join(
                s["text"] for s in budgeted_brief["entries"][0]["sections"]
            )
            budgeted_beta_text = "\n".join(
                s["text"] for s in budgeted_brief["entries"][1]["sections"]
            )
            assert "ALPHA_SEED_TOKEN" in budgeted_alpha_text
            assert "ALPHA_NEXT_TOKEN" in budgeted_alpha_text
            assert "ALPHA_PREV_TOKEN" not in budgeted_alpha_text
            assert "BETA_SEED_TOKEN" in budgeted_beta_text
            assert "BETA_PREV_TOKEN" not in budgeted_beta_text
            assert "BETA_NEXT_TOKEN" not in budgeted_beta_text

            suppressed_brief = await services.retrieval.context_brief(
                query="stitchmatchunique",
                strategy=RagStrategy.FTS_ONLY,
                limit=5,
                project="stitch-proj",
                byte_budget=8_000,
                record_budget=5,
                previously_delivered=[(alpha_ctx_id, expected_composite_hash)],
            )
            assert any(
                marker["context_id"] == alpha_ctx_id
                and marker["content_hash"] == expected_composite_hash
                for marker in suppressed_brief["already_delivered"]
            )
            assert all(
                entry["context_id"] != alpha_ctx_id
                for entry in suppressed_brief["entries"]
            )

            await session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == "alpha-c2")
                .values(
                    text="ALPHA_NEXT_EDITED " + ("z" * 200),
                    content_hash="alpha-h2-v2",
                )
            )
            await session.commit()

            changed_brief = await services.retrieval.context_brief(
                query="stitchmatchunique",
                strategy=RagStrategy.FTS_ONLY,
                limit=5,
                project="stitch-proj",
                byte_budget=8_000,
                record_budget=5,
                previously_delivered=[(alpha_ctx_id, expected_composite_hash)],
            )
            changed_alpha = next(
                e for e in changed_brief["entries"] if e["context_id"] == alpha_ctx_id
            )
            assert (
                changed_alpha["delivery_status"] == ContextBriefDeliveryStatus.CHANGED
            )
            assert (
                changed_alpha["content_hash"]
                == hashlib.sha256(b"alpha-h0:alpha-h1:alpha-h2-v2").hexdigest()
            )
            assert "ALPHA_NEXT_EDITED" in "\n".join(
                s["text"] for s in changed_alpha["sections"]
            )

            reader = ObsidianContextSiblingChunkReader(session=session)
            recall_filter = ContextRecallFilter(
                limit=5,
                kind=None,
                scope_identity=_project_scope("stitch-proj"),
                lifecycle_statuses=None,
            )
            pack = await services.retrieval.search(
                query="stitchmatchunique",
                strategy=RagStrategy.FTS_ONLY,
                limit=5,
                project="stitch-proj",
            )
            alpha_seed = next(m for m in pack.matches if m.context.id == alpha_ctx_id)

            stale_uuid_match = replace(
                alpha_seed,
                chunk=replace(alpha_seed.chunk, id="obsidian-chunk:stale-uuid"),
            )
            assert (
                await reader.fetch_sibling_chunks([stale_uuid_match], recall_filter)
                == {}
            )

            stale_hash_match = replace(
                alpha_seed,
                chunk=replace(alpha_seed.chunk, content_hash="stale-hash"),
            )
            assert (
                await reader.fetch_sibling_chunks([stale_hash_match], recall_filter)
                == {}
            )

            await session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == "alpha-c2")
                .values(created_at=generation_ts + timedelta(seconds=10))
            )
            await session.commit()
            fenced = await reader.fetch_sibling_chunks([alpha_seed], recall_filter)
            assert alpha_seed.chunk.id in fenced
            assert fenced[alpha_seed.chunk.id].prev_chunk is not None
            assert fenced[alpha_seed.chunk.id].next_chunk is None

            await session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == "alpha-c0")
                .values(created_at=generation_ts - timedelta(seconds=10))
            )
            await session.commit()
            assert await reader.fetch_sibling_chunks([alpha_seed], recall_filter) == {}

    anyio.run(scenario)


def test_phase1c_real_postgres_nine_branch_embedding_index_status(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        vault = tmp_path / "vault"
        target_model = "model-mid"
        target_dims = TEST_EMBEDDING_DIMENSIONS
        target_fp = "fp-mid"
        valid_vec = unit_vector(0)

        async with _database() as database, database.session() as session:
            await seed_obsidian_context(
                session,
                vault,
                note_id="emb_visible",
                title="Visible Embedded Note",
                body="# Visible\n\nNon-empty visible chunk content.",
                project="emb-proj",
                scope=ContextScope.PROJECT,
            )
            await seed_obsidian_context(
                session,
                vault,
                note_id="emb_archived",
                title="Archived Null Embedding Note",
                body="# Archived\n\nArchived chunk with null embedding.",
                project="emb-proj",
                scope=ContextScope.PROJECT,
                status="archived",
            )
            visible_chunks = list(
                (
                    await session.scalars(
                        select(ObsidianChunkORM).where(
                            ObsidianChunkORM.note_id == "emb_visible"
                        )
                    )
                ).all()
            )
            assert len(visible_chunks) == 1
            visible_chunk_id = visible_chunks[0].id
            session.add(
                ObsidianChunkORM(
                    id="emb-visible-empty-chunk",
                    note_id="emb_visible",
                    chunk_index=99,
                    heading_path=None,
                    text="   ",
                    token_count=0,
                    content_hash="empty-chunk-hash",
                    embedding=None,
                    embedding_fingerprint_key=None,
                    created_at=NOW,
                )
            )
            await session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == visible_chunk_id)
                .values(
                    embedding=valid_vec,
                    embedding_fingerprint_key=target_fp,
                )
            )
            await session.commit()

            store = ObsidianContextEmbeddingStore(session=session)
            assert (
                await store.embedding_index_status(
                    model_name=target_model,
                    dimensions=target_dims,
                    fingerprint_key=target_fp,
                )
                is RagHealthState.HEALTHY
            )

            single_chunk_mutations: list[tuple[str, dict[str, str | None]]] = [
                ("fp_null", {"embedding_fingerprint_key": None}),
                ("fp_lt", {"embedding_fingerprint_key": "fp-aaa"}),
                ("fp_gt", {"embedding_fingerprint_key": "fp-zzz"}),
            ]
            for label, mutation in single_chunk_mutations:
                await session.execute(
                    update(ObsidianChunkORM)
                    .where(ObsidianChunkORM.id == visible_chunk_id)
                    .values(
                        embedding=valid_vec,
                        embedding_fingerprint_key=target_fp,
                    )
                )
                await session.execute(
                    update(ObsidianChunkORM)
                    .where(ObsidianChunkORM.id == visible_chunk_id)
                    .values(**mutation)
                )
                await session.commit()
                status = await store.embedding_index_status(
                    model_name=target_model,
                    dimensions=target_dims,
                    fingerprint_key=target_fp,
                )
                assert status is RagHealthState.REINDEX_REQUIRED, (
                    f"branch {label} failed to trigger REINDEX_REQUIRED"
                )

            await session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == visible_chunk_id)
                .values(
                    embedding=valid_vec,
                    embedding_fingerprint_key=target_fp,
                )
            )
            session.add(
                ObsidianChunkORM(
                    id="emb-visible-pending-chunk",
                    note_id="emb_visible",
                    chunk_index=1,
                    heading_path="# Pending",
                    text="Newly written pending unembedded chunk.",
                    token_count=6,
                    content_hash="pending-chunk-hash",
                    embedding=None,
                    embedding_fingerprint_key=None,
                    created_at=NOW,
                )
            )
            await session.commit()
            assert (
                await store.embedding_index_status(
                    model_name=target_model,
                    dimensions=target_dims,
                    fingerprint_key=target_fp,
                )
                is RagHealthState.HEALTHY
            )
            source_status = await store.embedding_source_status(
                model_name=target_model,
                dimensions=target_dims,
                fingerprint_key=target_fp,
                current_fingerprint={"fingerprint_key": target_fp},
            )
            assert source_status.status is RagHealthState.HEALTHY
            assert source_status.total_rows == 2
            assert source_status.current_rows == 1
            assert source_status.stale_rows == 1
            assert source_status.missing_rows == 1

            for incompatible_fp in ("fp-aaa", "fp-zzz"):
                await session.execute(
                    update(ObsidianChunkORM)
                    .where(ObsidianChunkORM.id == "emb-visible-pending-chunk")
                    .values(embedding_fingerprint_key=incompatible_fp)
                )
                await session.commit()
                assert (
                    await store.embedding_index_status(
                        model_name=target_model,
                        dimensions=target_dims,
                        fingerprint_key=target_fp,
                    )
                    is RagHealthState.REINDEX_REQUIRED
                )
                mismatch_source_status = await store.embedding_source_status(
                    model_name=target_model,
                    dimensions=target_dims,
                    fingerprint_key=target_fp,
                    current_fingerprint={"fingerprint_key": target_fp},
                )
                assert mismatch_source_status.status is RagHealthState.REINDEX_REQUIRED

    anyio.run(scenario)


def test_phase1c_graph_projection_induced_and_ego_subgraph_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _node(note_id: str, title: str) -> ObsidianGraphProjectionNode:
        return ObsidianGraphProjectionNode(
            note_id=note_id,
            relative_path=f"Alexandria/Contexts/{note_id}.md",
            alexandria_type=AlexandriaNoteType.CONTEXT,
            title=title,
            status="active",
            project="graph-proj",
        )

    def _edge(
        edge_id: str,
        src: str,
        dst: str,
        relation: ObsidianRelationType = ObsidianRelationType.RELATED,
        confidence: float = 0.8,
        source_kind: ObsidianEdgeSourceKind = ObsidianEdgeSourceKind.WIKILINK,
    ) -> ObsidianGraphProjectionEdge:
        return ObsidianGraphProjectionEdge(
            edge_id=edge_id,
            source_note_id=src,
            source_path=f"Alexandria/Contexts/{src}.md",
            target_note_id=dst,
            target_path=f"Alexandria/Contexts/{dst}.md",
            relation=relation,
            confidence=confidence,
            source_kind=source_kind,
        )

    full_projection = ObsidianGraphProjection(
        nodes=(
            _node("n1", "Node One"),
            _node("n2", "Node Two"),
            _node("n3", "Node Three"),
            _node("u1", "Unrelated One"),
            _node("u2", "Unrelated Two"),
            _node("u3", "Unrelated Three"),
        ),
        edges=(
            _edge("e-12", "n1", "n2", ObsidianRelationType.SUPPORTS, 0.9),
            _edge("e-23", "n2", "n3", ObsidianRelationType.RELATED, 0.7),
            _edge("e-31", "n3", "n1", ObsidianRelationType.DERIVED_FROM, 0.6),
            _edge("e-u12", "u1", "u2", ObsidianRelationType.RELATED, 0.95),
            _edge("e-u23", "u2", "u3", ObsidianRelationType.SUPPORTS, 0.85),
        ),
    )

    observed_evidence_projections: list[ObsidianGraphProjection] = []
    observed_related_projections: list[ObsidianGraphProjection] = []
    real_context_evidence = graph_reads_module.context_evidence
    real_related_notes = graph_reads_module.related_notes

    def spy_context_evidence(
        projection: ObsidianGraphProjection,
        note_ids: tuple[str, ...],
    ) -> object:
        observed_evidence_projections.append(projection)
        return real_context_evidence(projection=projection, note_ids=note_ids)

    def spy_related_notes(
        projection: ObsidianGraphProjection,
        note_id: str,
        limit: int,
    ) -> object:
        observed_related_projections.append(projection)
        return real_related_notes(projection=projection, note_id=note_id, limit=limit)

    monkeypatch.setattr(repo_module, "context_evidence", spy_context_evidence)
    monkeypatch.setattr(repo_module, "related_notes", spy_related_notes)

    async def scenario() -> tuple[object, object]:
        repositories = create_postgresql_obsidian_graph_projection_repositories(
            database=cast(Database, object()),
            compute_provider=cast(IObsidianGraphProjectionComputeProvider, object()),
        )
        await repositories.writer.start_rebuild("parity-run", 1)
        await repositories.writer.write_rebuild_batch("parity-run", 1, full_projection)
        await repositories.writer.complete_rebuild("parity-run", 1)

        evidence = await repositories.reader.context_evidence(("n1", "n2"))
        related = await repositories.reader.related_notes("n1", limit=10)
        return evidence, related

    reader_evidence, reader_related = anyio.run(scenario)
    expected_evidence = real_context_evidence(
        projection=full_projection,
        note_ids=("n1", "n2"),
    )
    expected_related = real_related_notes(
        projection=full_projection,
        note_id="n1",
        limit=10,
    )

    assert reader_evidence == expected_evidence
    assert reader_related == expected_related
    assert len(observed_evidence_projections) == 1
    assert {n.note_id for n in observed_evidence_projections[0].nodes} == {"n1", "n2"}
    assert {e.edge_id for e in observed_evidence_projections[0].edges} == {"e-12"}
    assert len(observed_related_projections) == 1
    assert {n.note_id for n in observed_related_projections[0].nodes} == {
        "n1",
        "n2",
        "n3",
    }
    assert {e.edge_id for e in observed_related_projections[0].edges} == {
        "e-12",
        "e-31",
    }
