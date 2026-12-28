"""Focused contracts for embedding health hot-path and diagnostic probes."""

from __future__ import annotations

import asyncio

import anyio
import pytest
from tests.config_test_data import application_container
from tests.memory.noop_collaborators import (
    NoopContextEmbeddingBatchTransaction,
    StubContextSearchSource,
)

from app.memory.application.contexts.embedding import (
    context_embedding_health_service as health_module,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.domain.event_enum.context_enums import RagHealthState
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


@pytest.mark.usefixtures("restore_default_app_wiring")
def test_recall_health_ttl_cache_and_reindex_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """recall_health() must cache for 5.0s monotonic and invalidate on reindex."""
    container = application_container()
    online = container.memory
    background = container.maintenance_memory
    cache = online.recall_health_cache()
    now = [100.0]
    monkeypatch.setattr(health_module, "monotonic", lambda: now[0])
    state = [RagHealthState.REINDEX_REQUIRED]
    probes = 0
    invalidate_during_probe = [False]
    replacement_started = asyncio.Event()

    class _IndexSource(StubContextSearchSource):
        async def embedding_index_status(
            self,
            *,
            fingerprint_key: str,
        ) -> RagHealthState:
            del fingerprint_key
            nonlocal probes
            probes += 1
            await anyio.lowlevel.checkpoint()
            observed = state[0]
            if invalidate_during_probe[0]:
                invalidate_during_probe[0] = False
                state[0] = RagHealthState.REINDEX_REQUIRED
                cache.invalidate()
                # A waiting request must start the fresh probe before this one returns.
                await replacement_started.wait()
            else:
                replacement_started.set()
            return observed

    source = _IndexSource()
    kernel = create_native_context_retrieval_kernel_provider()
    embedding_service, indexer = (
        ContextEmbeddingService(
            provider=lane.embedding_provider(),
            vector_retrieval_enabled=True,
            search_sources=[source],
            retrieval_kernel_provider=kernel,
            batch_transaction=NoopContextEmbeddingBatchTransaction(),
            health_cache=lane.recall_health_cache(),
        )
        for lane in (online, background)
    )

    async def scenario() -> None:
        burst = await asyncio.gather(
            *(embedding_service.recall_health() for _ in range(12))
        )
        assert all(item.embedding is RagHealthState.REINDEX_REQUIRED for item in burst)
        assert probes == 1

        # Within 5.0s monotonic TTL, standalone recall_health avoids probing SQL again.
        now[0] = 104.9
        state[0] = RagHealthState.HEALTHY
        cached = await embedding_service.recall_health()
        assert cached.embedding is RagHealthState.REINDEX_REQUIRED
        assert probes == 1

        # Reindex invalidates the cache immediately so the next call sees HEALTHY.
        await indexer.reindex(limit=10)
        refreshed = await embedding_service.recall_health()
        assert refreshed.embedding is RagHealthState.HEALTHY
        assert probes == 2

        # Advancing >= 5.0 monotonic seconds expires the TTL cache naturally.
        now[0] = 110.0
        after_ttl = await embedding_service.recall_health()
        assert after_ttl.embedding is RagHealthState.HEALTHY
        assert probes == 3

        # A probe that an update overtook must not be cached.
        now[0] = 120.0
        replacement_started.clear()
        invalidate_during_probe[0] = True
        async with asyncio.timeout(3):
            refreshed = await asyncio.gather(
                embedding_service.recall_health(), embedding_service.recall_health()
            )
        assert all(
            item.embedding is RagHealthState.REINDEX_REQUIRED for item in refreshed
        )
        assert probes == 5

    anyio.run(scenario)
