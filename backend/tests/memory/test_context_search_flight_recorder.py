"""Shared embedding runtime and maintenance lease boundaries."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import anyio
from tests.in_process_index_lock import (
    InProcessOnlyLock,
    create_test_index_maintenance_coordinator,
)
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
from app.memory.application.retrieval.embeddings.embedding_fingerprint import (
    EmbeddingFingerprint,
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
from app.memory.domain.event_enum.context_enums import (
    RagHealthState,
    RagStrategy,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.platform.composition.memory import create_context_retrieval_runtime
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.types.extra_types import JSONObject


class _RuntimeSearchSource(IContextSearchSource):
    """Boundary fake recording search and embedding-index source calls."""

    def __init__(self) -> None:
        self.fts_calls = 0
        self.missing_chunk_scans = 0
        self.source_status_calls = 0

    async def search_fts(self, recall: ContextFtsRecall) -> list[ContextSearchMatch]:
        self.fts_calls += 1
        return []

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        return []

    async def chunks_missing_embeddings(
        self,
        *,
        fingerprint_key: str,
        limit: int,
        force: bool = False,
    ) -> list[ContextChunkRecord]:
        self.missing_chunk_scans += 1
        return []

    async def embedding_index_status(
        self,
        *,
        fingerprint_key: str,
    ) -> RagHealthState:
        return RagHealthState.HEALTHY

    async def embedding_source_status(
        self,
        *,
        fingerprint_key: str,
        current_fingerprint: JSONObject,
    ) -> ContextEmbeddingSourceStatus:
        self.source_status_calls += 1
        return ContextEmbeddingSourceStatus(
            source_name="runtime_test",
            status=RagHealthState.HEALTHY,
            total_rows=0,
            current_rows=0,
            stale_rows=0,
            missing_rows=0,
            current_fingerprint=current_fingerprint,
            stored_fingerprints=(),
        )

    async def update_chunk_embeddings(
        self,
        updates: list[ContextChunkEmbeddingUpdate],
    ) -> int:
        return len(updates)


class _FingerprintCountingProvider(FakeEmbeddingProvider):
    def __init__(self) -> None:
        super().__init__(model_name="runtime-test", dimensions=3)
        self.fingerprint_calls = 0

    def fingerprint(self) -> EmbeddingFingerprint:
        self.fingerprint_calls += 1
        return super().fingerprint()


class _RecordingCoordinator(IndexMaintenanceCoordinator):
    def __init__(self) -> None:
        super().__init__(process_lock=InProcessOnlyLock())
        self.operation_names: list[str] = []

    @asynccontextmanager
    async def operation(
        self,
        name: str,
        wait: bool = False,
    ) -> AsyncGenerator[None]:
        self.operation_names.append(name)
        async with super().operation(name=name, wait=wait):
            yield


def test_runtime_shares_embedding_source_and_exact_maintenance_scopes() -> None:
    """Runtime owners share the engine/source and its single task-scoped lease."""
    source = _RuntimeSearchSource()
    provider = _FingerprintCountingProvider()
    coordinator = _RecordingCoordinator()
    runtime = create_context_retrieval_runtime(
        search_sources=[source],
        retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
        embedding_provider=provider,
        vector_retrieval_enabled=True,
        graph_signal_provider=NoopGraphSignalProvider(),
        graph_candidate_expansion_provider=NoopGraphCandidateExpansionProvider(),
        index_maintenance_coordinator=coordinator,
        embedding_batch_transaction=NoopContextEmbeddingBatchTransaction(),
        sibling_chunk_reader=NoopSiblingChunkReader(),
        session_rollback=noop_session_rollback,
        health_cache=RecallHealthTtlCache(),
    )

    fingerprint_key = runtime.embedding.embedding_fingerprint_key
    assert fingerprint_key is not None
    assert runtime.search.embedding_fingerprint_key == fingerprint_key
    assert runtime.maintenance.embedding_fingerprint_key == fingerprint_key
    assert provider.fingerprint_calls == 1

    async def scenario() -> None:
        await runtime.search.search(
            query="runtime source identity",
            strategy=RagStrategy.FTS_ONLY,
            limit=1,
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
        await runtime.maintenance.reindex_embeddings(limit=1)
        await runtime.embedding.health_with_index_status()

    anyio.run(scenario)

    assert source.fts_calls > 0
    assert source.missing_chunk_scans > 0
    assert source.source_status_calls > 0
    assert coordinator.operation_names == [
        "embedding_reindex",
    ]
    assert coordinator.active_operation is None


def test_reindex_embeddings_waits_for_active_obsidian_note_write_lease() -> None:
    """Background embedding reindex queues behind an active note write instead of failing."""
    source = _RuntimeSearchSource()
    provider = _FingerprintCountingProvider()
    coordinator = create_test_index_maintenance_coordinator(
        allow_concurrent_writes=True
    )
    runtime = create_context_retrieval_runtime(
        search_sources=[source],
        retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
        embedding_provider=provider,
        vector_retrieval_enabled=True,
        graph_signal_provider=NoopGraphSignalProvider(),
        graph_candidate_expansion_provider=NoopGraphCandidateExpansionProvider(),
        index_maintenance_coordinator=coordinator,
        embedding_batch_transaction=NoopContextEmbeddingBatchTransaction(),
        sibling_chunk_reader=NoopSiblingChunkReader(),
        session_rollback=noop_session_rollback,
        health_cache=RecallHealthTtlCache(),
    )

    async def scheduling_barrier() -> None:
        loop = asyncio.get_running_loop()
        barrier: asyncio.Future[None] = loop.create_future()
        loop.call_soon(barrier.set_result, None)
        await barrier

    async def scenario() -> list[str]:
        events: list[str] = []
        write_entered = asyncio.Event()
        release_write = asyncio.Event()
        reindex_started = asyncio.Event()
        reindex_finished = asyncio.Event()

        async def active_note_write() -> None:
            async with coordinator.operation(
                "obsidian_explicit_note_write",
                wait=True,
            ):
                events.append("write-entered")
                write_entered.set()
                await release_write.wait()
                events.append("write-released")

        async def background_embedding_reindex() -> None:
            await write_entered.wait()
            reindex_started.set()
            result = await runtime.maintenance.reindex_embeddings(limit=5)
            assert result.scanned == 0
            events.append("reindex-completed")
            reindex_finished.set()

        async with asyncio.TaskGroup() as group:
            group.create_task(active_note_write())
            await write_entered.wait()
            group.create_task(background_embedding_reindex())
            await reindex_started.wait()
            await scheduling_barrier()
            await scheduling_barrier()
            assert not reindex_finished.is_set()
            assert source.missing_chunk_scans == 0
            assert coordinator.active_operation == "obsidian_explicit_note_write"
            release_write.set()

        return events

    events = anyio.run(scenario)

    assert events == [
        "write-entered",
        "write-released",
        "reindex-completed",
    ]
    assert source.missing_chunk_scans == 1
    assert coordinator.active_operation is None
