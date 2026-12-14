"""Focused contracts for embedding health hot-path and diagnostic probes."""

from __future__ import annotations

from collections.abc import Sequence

import anyio
import pytest
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)

from app.memory.application.contexts.embedding import (
    context_embedding_health_service as health_module,
)
from app.memory.application.contexts.embedding.context_embedding_health_service import (
    ContextEmbeddingHealthService,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.application.retrieval.embeddings.fake_embedding_provider import (
    FakeEmbeddingProvider,
)
from app.memory.domain.contracts.context_contracts import ContextChunkEmbeddingUpdate
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextVectorRecall,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextEmbeddingSourceStatus,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.shared.types.extra_types import JSONObject


def _provider() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        dimensions=384,
    )


def test_recall_health_skips_expensive_source_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Search requests should probe mismatch status without counting all source rows."""
    calls = {"index": 0, "diagnostics": 0}

    async def index_status(
        provider: EmbeddingProvider,
        sources: list[IContextSearchSource],
    ) -> RagHealthState:
        calls["index"] += 1
        return RagHealthState.HEALTHY

    async def source_statuses(
        provider: EmbeddingProvider,
        sources: list[IContextSearchSource],
    ) -> list[ContextEmbeddingSourceStatus]:
        calls["diagnostics"] += 1
        raise AssertionError("recall health must not calculate detailed diagnostics")

    monkeypatch.setattr(health_module, "_embedding_index_status", index_status)
    monkeypatch.setattr(health_module, "_embedding_source_statuses", source_statuses)
    service = ContextEmbeddingHealthService(
        provider=_provider(),
        vector_retrieval_enabled=True,
        search_sources=[],
    )

    health = anyio.run(service.recall_health)

    assert health.embedding is RagHealthState.HEALTHY
    assert health.default_strategy is RagStrategy.HYBRID
    assert health.source_statuses == ()
    assert calls == {"index": 1, "diagnostics": 0}


def test_recall_health_preserves_reindex_degradation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A persisted fingerprint mismatch should still disable vector recall."""

    async def index_status(
        provider: EmbeddingProvider,
        sources: list[IContextSearchSource],
    ) -> RagHealthState:
        return RagHealthState.REINDEX_REQUIRED

    monkeypatch.setattr(health_module, "_embedding_index_status", index_status)
    service = ContextEmbeddingHealthService(
        provider=_provider(),
        vector_retrieval_enabled=True,
        search_sources=[],
    )

    health = anyio.run(service.recall_health)

    assert health.embedding is RagHealthState.REINDEX_REQUIRED
    assert health.default_strategy is RagStrategy.FTS_ONLY
    assert health.source_statuses == ()
    assert any("REINDEX_REQUIRED" in warning for warning in health.warnings)


def test_diagnostic_health_derives_index_status_from_source_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The status endpoint should calculate detailed diagnostics only once per source."""
    expected = ContextEmbeddingSourceStatus(
        source_name="obsidian_vault",
        status=RagHealthState.HEALTHY,
        total_rows=12,
        current_rows=12,
        stale_rows=0,
        missing_rows=0,
        current_fingerprint={},
        stored_fingerprints=(),
    )
    calls = {"diagnostics": 0}

    async def source_statuses(
        provider: EmbeddingProvider,
        sources: list[IContextSearchSource],
    ) -> list[ContextEmbeddingSourceStatus]:
        calls["diagnostics"] += 1
        return [expected]

    async def unexpected_index_status(
        provider: EmbeddingProvider,
        sources: list[IContextSearchSource],
    ) -> RagHealthState:
        raise AssertionError(
            "diagnostic health must derive status from source diagnostics"
        )

    monkeypatch.setattr(health_module, "_embedding_source_statuses", source_statuses)
    monkeypatch.setattr(
        health_module,
        "_embedding_index_status",
        unexpected_index_status,
    )
    service = ContextEmbeddingHealthService(
        provider=_provider(),
        vector_retrieval_enabled=True,
        search_sources=[],
    )

    health = anyio.run(service.health_with_index_status)

    assert health.embedding is RagHealthState.HEALTHY
    assert health.default_strategy is RagStrategy.HYBRID
    assert health.source_statuses == (expected,)
    assert calls == {"diagnostics": 1}


def test_recall_health_ttl_cache_and_reindex_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """recall_health() must cache for 5.0s monotonic and invalidate on reindex."""
    now = [100.0]
    monkeypatch.setattr(health_module.time, "monotonic", lambda: now[0])
    state = [RagHealthState.REINDEX_REQUIRED]
    probe_calls = {"count": 0}

    class _IndexSource(IContextSearchSource):
        async def search_fts(
            self, recall: ContextFtsRecall
        ) -> list[ContextSearchMatch]:
            del recall
            return []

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

        async def embedding_index_status(
            self,
            *,
            model_name: str,
            dimensions: int,
            fingerprint_key: str,
        ) -> RagHealthState:
            del model_name, dimensions, fingerprint_key
            probe_calls["count"] += 1
            return state[0]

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

        async def update_chunk_embeddings(
            self,
            updates: list[ContextChunkEmbeddingUpdate],
        ) -> int:
            return len(updates)

    embedding_service = ContextEmbeddingService(
        provider=_provider(),
        vector_retrieval_enabled=True,
        search_sources=[_IndexSource()],
        retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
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

    anyio.run(scenario)
