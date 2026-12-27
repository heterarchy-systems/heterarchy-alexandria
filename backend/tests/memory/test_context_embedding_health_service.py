"""Focused contracts for embedding health hot-path and diagnostic probes."""

from __future__ import annotations

import anyio
import pytest
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider
from tests.memory.noop_collaborators import (
    NoopContextEmbeddingBatchTransaction,
    StubContextSearchSource,
)

from app.memory.application.contexts.embedding import (
    context_embedding_health_service as health_module,
)
from app.memory.application.contexts.embedding.context_embedding_health_service import (
    RecallHealthTtlCache,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.domain.event_enum.context_enums import RagHealthState
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


def _provider() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        dimensions=384,
    )


def test_recall_health_ttl_cache_and_reindex_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """recall_health() must cache for 5.0s monotonic and invalidate on reindex."""
    now = [100.0]
    monkeypatch.setattr(health_module.time, "monotonic", lambda: now[0])
    state = [RagHealthState.REINDEX_REQUIRED]
    probe_calls = {"count": 0}
    invalidate_during_probe = [False]

    class _IndexSource(StubContextSearchSource):
        async def embedding_index_status(
            self,
            *,
            fingerprint_key: str,
        ) -> RagHealthState:
            del fingerprint_key
            probe_calls["count"] += 1
            observed = state[0]
            if invalidate_during_probe[0]:
                invalidate_during_probe[0] = False
                embedding_service.health_service.invalidate_cache()
            return observed

    embedding_service = ContextEmbeddingService(
        provider=_provider(),
        vector_retrieval_enabled=True,
        search_sources=[_IndexSource()],
        retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
        batch_transaction=NoopContextEmbeddingBatchTransaction(),
        health_cache=RecallHealthTtlCache(),
    )

    async def scenario() -> None:
        first = await embedding_service.recall_health()
        assert first.embedding is RagHealthState.REINDEX_REQUIRED
        assert probe_calls["count"] == 1

        # Within 5.0s monotonic TTL, standalone recall_health avoids probing SQL again.
        now[0] = 104.9
        state[0] = RagHealthState.HEALTHY
        cached = await embedding_service.recall_health()
        assert cached.embedding is RagHealthState.REINDEX_REQUIRED
        assert probe_calls["count"] == 1

        # Reindex invalidates the cache immediately so the next call sees HEALTHY.
        await embedding_service.reindex(limit=10)
        refreshed = await embedding_service.recall_health()
        assert refreshed.embedding is RagHealthState.HEALTHY
        assert probe_calls["count"] == 2

        # Advancing >= 5.0 monotonic seconds expires the TTL cache naturally.
        now[0] = 110.0
        after_ttl = await embedding_service.recall_health()
        assert after_ttl.embedding is RagHealthState.HEALTHY
        assert probe_calls["count"] == 3

        # A probe that an update overtook must not be cached.
        now[0] = 120.0
        invalidate_during_probe[0] = True
        await embedding_service.recall_health()
        await embedding_service.recall_health()
        assert probe_calls["count"] == 5

    anyio.run(scenario)
