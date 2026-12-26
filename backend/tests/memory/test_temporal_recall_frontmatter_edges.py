"""Frontmatter temporal recall edge-case regression tests."""

from __future__ import annotations

from datetime import UTC, datetime

import anyio

from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
    temporal_state_from_context_metadata,
)
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextPack,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.entities.temporal_recall_entities import MemoryTemporalRecallPack
from app.memory.domain.event_enum.context_enums import (
    ContextContentFormat,
    ContextImportance,
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    ContextSourceType,
    ContextStorageStatus,
    MemoryFunction,
    RagStrategy,
)
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.memory.domain.types.context_payload_types import ContextMetadataPayload

BASE_TIME = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)


class _UnusedTemporalSearchPort(ContextTemporalSearchPort):
    """Typed stub for apply_view tests that never issue live search queries."""

    async def search(
        self,
        query: str,
        *,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 10,
        project: str | None,
        kind: ContextKind | None,
        include_scopes: list[ContextScope] | None,
        workspace_id: str | None,
        agent_id: str | None,
        user_id: str | None,
        session_id: str | None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None,
        prefer_memory_functions: list[MemoryFunction] | None,
        created_after: datetime | None,
        created_before: datetime | None,
        report_period: str | None = None,
        include_vector_candidates: bool = False,
        known_at: datetime | None = None,
        entity: str | None = None,
    ) -> ContextPack:
        del (
            query,
            strategy,
            limit,
            project,
            kind,
            include_scopes,
            workspace_id,
            agent_id,
            user_id,
            session_id,
            include_lifecycle_statuses,
            prefer_memory_functions,
            created_after,
            created_before,
            entity,
        )
        raise AssertionError("apply_view must not execute a backend search")


def _context_match(
    context_id: str,
    *,
    created_at: datetime = BASE_TIME,
    context_metadata: ContextMetadataPayload | None = None,
) -> ContextSearchMatch:
    context = ContextRecord(
        id=context_id,
        kind=ContextKind.MEMORY,
        title=f"Memory {context_id}",
        summary="Deterministic temporal fixture.",
        content="Deterministic temporal fixture body.",
        content_format=ContextContentFormat.MARKDOWN,
        project="heterarchy-alexandria",
        scope=ContextScope.PROJECT,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        visibility=ContextScope.PROJECT,
        source_agent="test",
        source_type=ContextSourceType.AGENT,
        importance=ContextImportance.MEDIUM,
        tags=(),
        status=ContextStorageStatus.SAVED,
        quality_score=100,
        warnings=(),
        restore_prompt=None,
        context_metadata=context_metadata or {},
        created_at=created_at,
        updated_at=created_at,
        last_accessed_at=None,
        expires_at=None,
        archived_at=None,
        access_count=0,
        is_archived=False,
        memory_function=None,
    )
    return ContextSearchMatch(
        context=context,
        chunk=ContextChunkRecord(
            id=f"chunk-{context_id}",
            context_id=context_id,
            chunk_index=0,
            heading="Temporal",
            content=context.content,
            token_count=4,
            content_hash=f"hash-{context_id}",
            chunk_metadata={},
            created_at=created_at,
        ),
        score=0.9,
        fts_score=0.9,
        vector_score=None,
        why_retrieved="fixture",
        graph_score=None,
    )


def _pack(*matches: ContextSearchMatch) -> ContextPack:
    return ContextPack(
        query="temporal policy",
        strategy=RagStrategy.HYBRID,
        effective_strategy=RagStrategy.HYBRID,
        warnings=(),
        recall_scopes=(ContextScope.PROJECT,),
        matches=matches,
    )


def test_future_valid_to_remains_current_while_expired_valid_to_is_filtered() -> None:
    """A future valid_to stays CURRENT while an already-expired valid_to is excluded."""
    future_match = _context_match(
        "obsidian:future-valid",
        context_metadata={
            "valid_from": "2026-09-01T00:00:00Z",
            "valid_to": "2099-01-01T00:00:00Z",
        },
    )
    expired_match = _context_match(
        "obsidian:expired-valid",
        context_metadata={
            "valid_from": "2024-01-01T00:00:00Z",
            "valid_to": "2025-01-01T00:00:00Z",
        },
    )
    eval_now = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    future_state = temporal_state_from_context_metadata(
        future_match.context,
        now=eval_now,
    )
    expired_state = temporal_state_from_context_metadata(
        expired_match.context,
        now=eval_now,
    )
    assert future_state is not None
    assert future_state.is_current is True
    assert expired_state is not None
    assert expired_state.is_current is False

    service = MemoryTemporalRecallService(_UnusedTemporalSearchPort())

    async def scenario() -> MemoryTemporalRecallPack:
        return await service.apply_view(
            _pack(future_match, expired_match),
            MemoryTemporalRecallRequest(
                query="temporal policy",
                mode=MemoryTemporalRecallMode.CURRENT,
                as_of=None,
                known_at=None,
                project=None,
                kind=None,
                workspace_id=None,
                agent_id=None,
                user_id=None,
                session_id=None,
            ),
        )

    result = anyio.run(scenario)
    assert [item.match.context.id for item in result.matches] == [
        "obsidian:future-valid"
    ]
    assert result.matches[0].is_current is True


def test_frontmatter_relation_and_supersede_ids_never_double_prefix_obsidian() -> None:
    """Already-prefixed obsidian IDs must not produce obsidian:obsidian: entries."""
    match = _context_match(
        "obsidian:note-current",
        context_metadata={
            "superseded_by_context_id": "obsidian:note-next",
            "supersedes_context_id": "note-prev",
            "supports": [
                {"id": "obsidian:note-a"},
                {"id": "note-b"},
            ],
            "related": [{"id": "obsidian:note-c"}],
        },
    )
    state = temporal_state_from_context_metadata(match.context, now=BASE_TIME)
    assert state is not None
    assert state.superseded_by == ("obsidian:note-next",)
    assert state.supersedes == ("obsidian:note-prev",)
    assert state.relation_summary == (
        "supports:obsidian:note-a",
        "supports:obsidian:note-b",
        "related:obsidian:note-c",
    )

    service = MemoryTemporalRecallService(_UnusedTemporalSearchPort())

    async def scenario() -> MemoryTemporalRecallPack:
        return await service.apply_view(
            _pack(match),
            MemoryTemporalRecallRequest(
                query="temporal policy",
                mode=MemoryTemporalRecallMode.ALL,
                as_of=None,
                known_at=None,
                project=None,
                kind=None,
                workspace_id=None,
                agent_id=None,
                user_id=None,
                session_id=None,
            ),
        )

    result = anyio.run(scenario)
    assert len(result.matches) == 1
    rendered = (
        result.matches[0].superseded_by
        + result.matches[0].supersedes
        + result.matches[0].relation_summary
    )
    assert all("obsidian:obsidian:" not in entry for entry in rendered)


def test_historical_recall_without_valid_from_enforces_recorded_at_cutoff() -> None:
    """HISTORICAL recall without valid_from must exclude notes recorded after as_of."""
    later_recorded = _context_match(
        "obsidian:later-recorded",
        created_at=datetime(2026, 8, 1, 0, 0, tzinfo=UTC),
        context_metadata={"recorded_at": "2026-10-01T00:00:00Z"},
    )
    relation_only_future_created = _context_match(
        "obsidian:relation-only-future",
        created_at=datetime(2026, 10, 1, 0, 0, tzinfo=UTC),
        context_metadata={"related": [{"id": "obsidian:peer"}]},
    )
    service = MemoryTemporalRecallService(_UnusedTemporalSearchPort())
    pack = _pack(later_recorded, relation_only_future_created)

    async def scenario(as_of: datetime) -> list[str]:
        result = await service.apply_view(
            pack,
            MemoryTemporalRecallRequest(
                query="temporal policy",
                mode=MemoryTemporalRecallMode.HISTORICAL,
                as_of=as_of,
                known_at=None,
                project=None,
                kind=None,
                workspace_id=None,
                agent_id=None,
                user_id=None,
                session_id=None,
            ),
        )
        return [item.match.context.id for item in result.matches]

    assert anyio.run(scenario, datetime(2026, 9, 15, 0, 0, tzinfo=UTC)) == []
    assert anyio.run(scenario, datetime(2026, 10, 1, 0, 0, tzinfo=UTC)) == [
        "obsidian:later-recorded",
        "obsidian:relation-only-future",
    ]
