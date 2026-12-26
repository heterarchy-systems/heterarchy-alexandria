"""Lexical query fallback execution policy tests."""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from typing import cast

import anyio
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider
from tests.memory.noop_collaborators import (
    NoopContextEmbeddingBatchTransaction,
    NoopGraphCandidateExpansionProvider,
    NoopGraphSignalProvider,
    NoopSiblingChunkReader,
    noop_session_rollback,
)

from app.memory.application.contexts.embedding.context_embedding_health_service import (
    RecallHealthTtlCache,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.context_retrieval_lane_executor import (
    ContextRetrievalLaneExecutor,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    recall_request_cache_scope,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextRecallFilter,
    ContextVectorRecall,
    ScopeIdentity,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import ContextScope, RagStrategy
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


@dataclass(frozen=True, slots=True)
class _FakeContext:
    id: str


@dataclass(frozen=True, slots=True)
class _FakeChunk:
    id: str


@dataclass(frozen=True, slots=True)
class _FakeMatch:
    context: _FakeContext
    chunk: _FakeChunk
    score: float
    fts_score: float | None = 1.0
    vector_score: float | None = None
    graph_score: float | None = None
    why_retrieved: str = "test"


class _RecordingFtsSource:
    def __init__(self, responses: dict[str, list[ContextSearchMatch]]) -> None:
        self.queries: list[str] = []
        self.batch_calls: list[tuple[str, ...]] = []
        self._responses = responses

    async def search_fts(self, recall: ContextFtsRecall) -> list[ContextSearchMatch]:
        variants = recall.queries if recall.queries else (recall.query,)
        self.batch_calls.append(variants)
        for variant in variants:
            self.queries.append(variant)
            matches = self._responses.get(variant, [])
            if matches:
                return matches
        return []


class _FailingEmbeddingService:
    vector_recall = None

    async def recall_health(self) -> None:
        raise AssertionError("FTS_ONLY must not probe vector dependency health")


def _match(context_id: str, score: float = 1.0) -> ContextSearchMatch:
    return cast(
        ContextSearchMatch,
        _FakeMatch(
            context=_FakeContext(id=context_id),
            chunk=_FakeChunk(id=f"chunk-{context_id}"),
            score=score,
        ),
    )


def _recall(query: str) -> ContextFtsRecall:
    return ContextFtsRecall(
        query=query,
        recall_filter=ContextRecallFilter(
            limit=5,
            kind=None,
            scope_identity=ScopeIdentity(
                include_scopes=(ContextScope.GLOBAL,),
                project=None,
                workspace_id=None,
                agent_id=None,
                user_id=None,
                session_id=None,
            ),
            lifecycle_statuses=None,
            created_after=None,
            created_before=None,
        ),
        original_query=None,
    )


def _lane_executor(source: _RecordingFtsSource) -> ContextRetrievalLaneExecutor:
    return ContextRetrievalLaneExecutor(
        search_sources=[cast(IContextSearchSource, source)],
        embedding_service=cast(ContextEmbeddingService, object()),
        retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
    )


def test_fts_only_search_skips_vector_health_probe() -> None:
    """Lexical-only recall should not pay for vector fingerprint health checks."""
    source = _RecordingFtsSource({})
    service = ContextSearchService(
        search_sources=[cast(IContextSearchSource, source)],
        embedding_service=cast(ContextEmbeddingService, _FailingEmbeddingService()),
        retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
        graph_signal_provider=NoopGraphSignalProvider(),
        graph_candidate_expansion_provider=NoopGraphCandidateExpansionProvider(),
        sibling_chunk_reader=NoopSiblingChunkReader(),
        session_rollback=noop_session_rollback,
    )

    async def scenario():
        return await service.search(
            query="exact lexical query",
            strategy=RagStrategy.FTS_ONLY,
            limit=5,
            project=None,
            kind=None,
            include_scopes=None,
            workspace_id=None,
            agent_id=None,
            user_id=None,
            session_id=None,
            include_lifecycle_statuses=None,
            prefer_memory_functions=None,
            created_after=None,
            created_before=None,
        )

    pack = anyio.run(scenario)

    assert pack.matches == ()


def test_fts_original_match_stops_before_broader_fallbacks() -> None:
    """A non-empty original lexical query should not execute broader variants."""
    query = "검색 품질 개선을 위해서 뭐가 있을까요?"
    source = _RecordingFtsSource({query: [_match("original")]})

    matches = anyio.run(
        _lane_executor(source).retrieve,
        query,
        RagStrategy.FTS_ONLY,
        _recall(query).recall_filter,
    )

    assert [match.context.id for match in matches] == ["original"]
    assert len(source.batch_calls) == 1
    assert source.queries == [query]


def test_fts_empty_original_uses_first_nonempty_focused_fallback() -> None:
    """Focused lexical variants should execute in one batched source call."""
    query = "검색 품질 개선을 위해서 뭐가 있을까요?"
    focused = "검색 품질"
    source = _RecordingFtsSource({focused: [_match("focused")]})

    matches = anyio.run(
        _lane_executor(source).retrieve,
        query,
        RagStrategy.FTS_ONLY,
        _recall(query).recall_filter,
    )

    assert [match.context.id for match in matches] == ["focused"]
    assert len(source.batch_calls) == 1
    assert len(source.batch_calls[0]) > 1
    assert source.queries == [query, "검색 품질 개선을", focused]


def test_hybrid_overlaps_fts_and_cold_query_embedding_without_concurrent_sql() -> None:
    """HYBRID must overlap off-thread embed_query with FTS and serialize SQL calls."""
    embed_started = threading.Event()
    fts_observed_embed = threading.Event()

    class _SyncProofProvider(FakeEmbeddingProvider):
        def __init__(self) -> None:
            super().__init__(dimensions=4)
            self.embed_calls = 0

        def embed_query(self, text: str) -> list[float]:
            self.embed_calls += 1
            embed_started.set()
            assert fts_observed_embed.wait(timeout=3.0)
            return super().embed_query(text)

    class _OverlapSource:
        def __init__(self) -> None:
            self.in_sql = False
            self.concurrent_sql_detected = False
            self.vector_calls = 0

        async def search_fts(
            self, recall: ContextFtsRecall
        ) -> list[ContextSearchMatch]:
            del recall
            if self.in_sql:
                self.concurrent_sql_detected = True
            self.in_sql = True
            try:
                assert await anyio.to_thread.run_sync(
                    lambda: embed_started.wait(timeout=3.0)
                )
                fts_observed_embed.set()
                return [_match("fts-hit", score=0.9)]
            finally:
                self.in_sql = False

        async def search_vector(
            self, recall: ContextVectorRecall
        ) -> list[ContextSearchMatch]:
            del recall
            if self.in_sql:
                self.concurrent_sql_detected = True
            self.in_sql = True
            try:
                self.vector_calls += 1
                return [
                    replace(
                        _match("vec-hit", score=0.8), fts_score=None, vector_score=0.8
                    )
                ]
            finally:
                self.in_sql = False

    provider = _SyncProofProvider()
    source = _OverlapSource()
    kernel = create_native_context_retrieval_kernel_provider()
    sources = [cast(IContextSearchSource, source)]
    embedding = ContextEmbeddingService(
        provider=provider,
        vector_retrieval_enabled=True,
        search_sources=sources,
        retrieval_kernel_provider=kernel,
        batch_transaction=NoopContextEmbeddingBatchTransaction(),
        health_cache=RecallHealthTtlCache(),
    )
    executor = ContextRetrievalLaneExecutor(
        search_sources=sources,
        embedding_service=embedding,
        retrieval_kernel_provider=kernel,
    )
    recall_filter = _recall("hybrid overlap query").recall_filter

    async def scenario() -> tuple[list[ContextSearchMatch], list[ContextSearchMatch]]:
        with recall_request_cache_scope():
            cold = await executor.retrieve(
                "hybrid overlap query",
                RagStrategy.HYBRID,
                recall_filter,
            )
            warm = await executor.retrieve(
                "hybrid overlap query",
                RagStrategy.HYBRID,
                recall_filter,
            )
            return cold, warm

    cold_matches, warm_matches = anyio.run(scenario)

    assert not source.concurrent_sql_detected
    assert provider.embed_calls == 1
    assert source.vector_calls == 2
    assert {m.context.id for m in cold_matches} == {"fts-hit", "vec-hit"}
    assert {m.context.id for m in warm_matches} == {"fts-hit", "vec-hit"}
