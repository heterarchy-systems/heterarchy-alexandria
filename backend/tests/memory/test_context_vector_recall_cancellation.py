from __future__ import annotations

import asyncio
import threading
from contextlib import suppress
from typing import cast

import anyio
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider

from app.memory.application.contexts.embedding.context_vector_recall_service import (
    ContextVectorRecallService,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    ContextVectorRecall,
    ScopeIdentity,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import ContextScope
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


class _BlockingEmbeddingProvider(FakeEmbeddingProvider):
    def __init__(self) -> None:
        super().__init__(dimensions=2)
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()

    def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        self.started.set()
        if not self.release.wait(timeout=5):
            raise TimeoutError("Test did not release the blocked embedding")
        return [0.25, 0.75]


class _RecordingVectorSource:
    def __init__(self) -> None:
        self.calls = 0

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        self.calls += 1
        return []


def test_cancelled_recall_drains_shared_inference_without_cancelling_a_peer() -> None:
    provider = _BlockingEmbeddingProvider()
    source = _RecordingVectorSource()
    service = ContextVectorRecallService(
        provider=provider,
        search_sources=[cast(IContextSearchSource, source)],
        retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
    )
    recall_filter = ContextRecallFilter(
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
    )

    other = ContextVectorRecallService(
        provider=provider,
        search_sources=[],
        retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
    )

    async def scenario() -> None:
        search_task = asyncio.create_task(
            service.search("query", recall_filter, query_embedding=None)
        )
        try:
            assert await asyncio.to_thread(provider.started.wait, timeout=3)
            peer = asyncio.create_task(other.embed_query("query"))
            await anyio.wait_all_tasks_blocked()
            search_task.cancel()
            await anyio.wait_all_tasks_blocked()
            assert not search_task.done()
        finally:
            provider.release.set()
            with suppress(asyncio.CancelledError):
                await search_task

        assert search_task.cancelled()
        assert await peer == (0.25, 0.75)
        assert provider.calls == 1
        assert source.calls == 0

    anyio.run(scenario)
