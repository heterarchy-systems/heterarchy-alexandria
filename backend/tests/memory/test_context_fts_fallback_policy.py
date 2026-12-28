"""Lexical query fallback execution policy tests."""

from __future__ import annotations

import threading

import anyio
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider
from tests.memory.noop_collaborators import (
    NoopContextEmbeddingBatchTransaction,
    StubContextSearchSource,
    make_context_match,
)

from app.memory.application.contexts.embedding.context_embedding_health_service import (
    RecallHealthTtlCache,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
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
    validated_scope_identity,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import ContextScope, RagStrategy
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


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

    class _OverlapSource(StubContextSearchSource):
        def __init__(self) -> None:
            super().__init__()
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
                return [make_context_match("fts-hit", score=0.9)]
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
                    make_context_match(
                        "vec-hit", score=0.8, set_fts_score=True, vector_score=0.8
                    )
                ]
            finally:
                self.in_sql = False

    provider = _SyncProofProvider()
    source = _OverlapSource()
    kernel = create_native_context_retrieval_kernel_provider()
    sources: list[IContextSearchSource] = [source]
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
    recall_filter = ContextRecallFilter(
        limit=5,
        kind=None,
        scope_identity=validated_scope_identity(
            (ContextScope.GLOBAL,), None, None, None, None, None
        ),
        lifecycle_statuses=None,
        created_after=None,
        created_before=None,
    )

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
