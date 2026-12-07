"""Deterministic contract and counterexample tests for Pure-RA Phase 1 invariants."""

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
    KeywordEmbeddingProvider,
    unit_vector,
)
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)
from tests.memory.context_services import create_context_services
from tests.memory.obsidian_context_seed import seed_obsidian_context
from tests.memory.test_context_graph_candidate_expansion_service import (
    _RecordingHydrator,
)
from tests.memory.test_high_level_recall import (
    _ExactEmpty,
    _ExactOne,
    _SearchFake,
    _TemporalFake,
)

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.graph.context_graph_candidate_expansion_service import (
    ContextGraphCandidateExpansionService,
)
from app.memory.application.contexts.records.context_search_executor import (
    ContextSearchExecutor,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.contexts.records.context_service_ports import (
    ContextSearchDiagnosticsPort,
)
from app.memory.application.retrieval.context_brief import build_context_brief
from app.memory.application.retrieval.context_brief_markdown import BudgetedMarkdown
from app.memory.application.retrieval.context_pack import (
    build_context_pack,
    select_pack_matches,
)
from app.memory.application.retrieval.recall.recall_historical import (
    HistoricalRecallCascade,
)
from app.memory.application.retrieval.recall.recall_policy import (
    FTS_GATE_THRESHOLD,
    VECTOR_GATE_THRESHOLD,
    RecallMatchPolicy,
)
from app.memory.application.retrieval.recall.recall_result import with_provenance
from app.memory.application.retrieval.recall.recall_service import RecallService
from app.memory.application.retrieval.recall.recall_stages import RecallStageExecutor
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.domain.contracts.context_contracts import ContextChunkEmbeddingUpdate
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextRecallFilter,
    ContextVectorRecall,
    ScopeIdentity,
    validated_scope_identity,
)
from app.memory.domain.contracts.recall_contracts import (
    RecallExactSelector,
    RecallRequest,
)
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextEmbeddingSourceStatus,
    ContextPack,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.entities.temporal_recall_entities import MemoryTemporalRecallPack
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
from app.memory.domain.event_enum.recall_enums import (
    RecallOutcome,
    RecallProjectAffinity,
    RecallRoute,
    RecallScopeMode,
    RecallStageStatus,
)
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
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
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_graph_candidate_hydrator import (
    ObsidianGraphCandidateHydrator,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphCandidatePathHop,
    ObsidianGraphCandidateSelectionResult,
    ObsidianGraphProjection,
    ObsidianGraphProjectionEdge,
    ObsidianGraphProjectionNode,
    ObsidianGraphSelectedCandidate,
    ObsidianGraphTitleRelevance,
    ObsidianGraphTraversalRequest,
    ObsidianGraphTraversalResult,
    ObsidianGraphTraversalVisit,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianRelationType,
)
from app.obsidian.domain.event_enum.obsidian_graph_enums import (
    ObsidianGraphTraversalDirection,
)
from app.obsidian.domain.repositories.obsidian_graph_candidate_selection_compute_provider import (
    IObsidianGraphCandidateSelectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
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
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)
from app.shared.exceptions.memory_context_exceptions import (
    MemoryContextBriefBudgetError,
    MemoryContextValidationError,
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


def _make_match(
    context_id: str,
    *,
    title: str | None = None,
    content: str = "## Goal\nDeterministic contract evidence.",
    score: float = 0.5,
    fts_score: float | None = 0.5,
    vector_score: float | None = None,
    project: str | None = "alexandria",
    scope: ContextScope = ContextScope.PROJECT,
    chunk_index: int = 0,
    chunk_id: str | None = None,
    content_hash: str | None = None,
    heading: str | None = "Goal",
    metadata: ContextMetadataPayload | None = None,
    obsidian_note_id: str | None = None,
) -> ContextSearchMatch:
    context_metadata = ContextMetadataPayload()
    if metadata is not None:
        context_metadata.update(metadata)
    if obsidian_note_id is not None:
        context_metadata["obsidian_note_id"] = obsidian_note_id
        context_metadata.setdefault(
            "canonical_context_id", f"obsidian:{obsidian_note_id}"
        )
    else:
        context_metadata.setdefault("canonical_context_id", context_id)
    context = ContextRecord(
        id=context_id,
        kind=ContextKind.HANDOFF,
        title=title or f"Title {context_id}",
        summary="contract summary",
        content=content,
        content_format=ContextContentFormat.MARKDOWN,
        project=project,
        scope=scope,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        visibility=scope,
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
    chunk_metadata = ContextMetadataPayload()
    if obsidian_note_id is not None:
        chunk_metadata["obsidian_note_id"] = obsidian_note_id
    chunk = ContextChunkRecord(
        id=chunk_id or f"chunk-{context_id}-{chunk_index}",
        context_id=context_id,
        chunk_index=chunk_index,
        heading=heading,
        content=content,
        token_count=max(1, len(content.split())),
        content_hash=content_hash or f"hash-{context_id}-{chunk_index}",
        chunk_metadata=chunk_metadata,
        created_at=NOW,
    )
    return ContextSearchMatch(
        context=context,
        chunk=chunk,
        score=score,
        fts_score=fts_score,
        vector_score=vector_score,
        why_retrieved="test evidence",
    )


def _empty_temporal_fake() -> _TemporalFake:
    return _TemporalFake(
        MemoryTemporalRecallPack(
            query="",
            mode=MemoryTemporalRecallMode.CURRENT,
            as_of=None,
            strategy=RagStrategy.HYBRID,
            effective_strategy=RagStrategy.HYBRID,
            warnings=(),
            recall_scopes=(ContextScope.GLOBAL,),
            matches=(),
            context_pack="",
        )
    )


# ---------------------------------------------------------------------------
# 1. D1 — Single Sort Authority (Recall & Pack/Brief)
# ---------------------------------------------------------------------------


def test_d1_recall_preserves_rust_rrf_rank_promotes_confident_fallback_and_pack_keeps_order() -> (
    None
):
    rrf_rank_1 = with_provenance(
        _make_match(
            "ctx-rrf-1",
            score=0.0326,
            fts_score=0.20,
            vector_score=0.950,
        ),
        route=RecallRoute.PRIMARY_SEMANTIC,
        affinity=RecallProjectAffinity.PRIMARY,
        exact_contribution=None,
        temporal_eligible=True,
    )
    rrf_rank_2 = with_provenance(
        _make_match(
            "ctx-rrf-2",
            score=0.0320,
            fts_score=0.15,
            vector_score=0.980,
        ),
        route=RecallRoute.PRIMARY_SEMANTIC,
        affinity=RecallProjectAffinity.PRIMARY,
        exact_contribution=None,
        temporal_eligible=True,
    )

    # Confirm confidence no longer adds a +0.10 bonus and rank #2 has strictly higher confidence.
    assert rrf_rank_1.provenance.confidence == pytest.approx(0.950)
    assert rrf_rank_2.provenance.confidence == pytest.approx(0.980)
    assert rrf_rank_2.provenance.confidence > rrf_rank_1.provenance.confidence

    deduped_primary = RecallMatchPolicy.deduplicate_matches(
        [rrf_rank_1, rrf_rank_2],
        limit=5,
    )
    assert [item.match.context.id for item in deduped_primary] == [
        "ctx-rrf-1",
        "ctx-rrf-2",
    ]

    # Gate-confident RELATED / GLOBAL fallback matches (promoted=0) outrank
    # unconfident PRIMARY noise (vector_score=0.930 < 0.9490, fts_score=None -> promoted=1).
    primary_noise = with_provenance(
        _make_match(
            "ctx-primary-noise",
            score=0.016,
            fts_score=None,
            vector_score=0.930,
        ),
        route=RecallRoute.PRIMARY_SEMANTIC,
        affinity=RecallProjectAffinity.PRIMARY,
        exact_contribution=None,
        temporal_eligible=True,
    )
    related_confident = with_provenance(
        _make_match(
            "ctx-related-hit",
            project="forge",
            score=0.015,
            fts_score=0.16,
            vector_score=None,
        ),
        route=RecallRoute.RELATED_PROJECT_SEMANTIC,
        affinity=RecallProjectAffinity.RELATED,
        exact_contribution=None,
        temporal_eligible=True,
    )
    global_confident = with_provenance(
        _make_match(
            "ctx-global-hit",
            project=None,
            scope=ContextScope.GLOBAL,
            score=0.014,
            fts_score=None,
            vector_score=0.955,
        ),
        route=RecallRoute.GLOBAL_SEMANTIC,
        affinity=RecallProjectAffinity.GLOBAL,
        exact_contribution=None,
        temporal_eligible=True,
    )

    deduped_fallback = RecallMatchPolicy.deduplicate_matches(
        [primary_noise, global_confident, related_confident],
        limit=5,
    )
    assert [item.match.context.id for item in deduped_fallback] == [
        "ctx-related-hit",
        "ctx-global-hit",
        "ctx-primary-noise",
    ]

    # select_pack_matches keeps first-seen canonical input order without -score re-sort.
    low_score_first = _make_match("ctx-first", score=0.02, chunk_index=0)
    high_score_second = _make_match("ctx-second", score=0.99, chunk_index=0)
    dup_first_higher_score = _make_match("ctx-first", score=0.95, chunk_index=1)

    selected = select_pack_matches(
        [low_score_first, high_score_second, dup_first_higher_score]
    )
    assert [match.context.id for match in selected] == ["ctx-first", "ctx-second"]
    assert selected[0].chunk.id == low_score_first.chunk.id


# ---------------------------------------------------------------------------
# 2. C-1 / D2 — Brief Ledger Integrity
# ---------------------------------------------------------------------------


def test_c1_d2_brief_zero_section_rollback_prevents_ghost_headers_and_dangling_entries() -> (
    None
):
    query = "ledger"
    first = _make_match(
        "ctx-1",
        title="First",
        content="## Goal\n" + ("a" * 120),
        content_hash=hashlib.sha256(b"ctx-1").hexdigest(),
    )
    second = _make_match(
        "ctx-2",
        title="Second",
        content="## Goal\n" + ("b" * 120),
        content_hash=hashlib.sha256(b"ctx-2").hexdigest(),
    )

    # Compute the exact byte budget where frame + `## Entries` + entry 1 placeholder header
    # fits, plus 5 bytes (less than `\n#### Goal\n` + 1 UTF-8 char = 12 bytes).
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

    # Now give enough budget for entry 1 in full + entry 2 header-only (+ 5 bytes, too small
    # for `#### Goal\n` + 1 char): entry 1 is delivered cleanly and entry 2 is rolled back
    # with zero ghost header and a BYTE_BUDGET omission record.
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

    # Whitespace-only match yields 0 deliverable sections -> fails closed (no dangling ## Entries).
    empty_body = _make_match("ctx-empty", content="   \n  ")
    with pytest.raises(MemoryContextBriefBudgetError):
        build_context_brief(query=query, matches=[empty_body], byte_budget=2_000)


def test_c1_d2_brief_partial_hash_and_edit_cycle_reversion() -> None:
    match = _make_match(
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

    # Passing (context_id, partial_hash) into a subsequent full-budget brief NEVER suppresses
    # and re-delivers the full entry as CHANGED.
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

    # h1 -> h2 -> h1 edit cycle: previously_delivered has [(ctx, h1), (ctx, h2)] while
    # current hash reverted to h1 -> last-wins h2 != h1 -> re-delivered as CHANGED.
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


# ---------------------------------------------------------------------------
# 3. D3 — Brief Temporal CURRENT & valid_from
# ---------------------------------------------------------------------------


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


def test_d3_context_brief_filters_superseded_expired_future_valid_from_and_overfetches() -> (
    None
):
    superseded = _make_match(
        "ctx-superseded",
        score=0.95,
        metadata={
            "recorded_at": "2025-01-01T00:00:00Z",
            "valid_from": "2025-01-01T00:00:00Z",
            "superseded_by_context_id": "ctx-current-1",
        },
    )
    expired = _make_match(
        "ctx-expired",
        score=0.90,
        metadata={
            "recorded_at": "2025-01-01T00:00:00Z",
            "valid_from": "2025-01-01T00:00:00Z",
            "valid_to": "2025-06-01T00:00:00Z",
        },
    )
    future_valid_from = _make_match(
        "ctx-future",
        score=0.85,
        metadata={
            "recorded_at": "2026-01-01T00:00:00Z",
            "valid_from": "2099-01-01T00:00:00Z",
        },
    )
    current_1 = _make_match(
        "ctx-current-1",
        score=0.80,
        metadata={
            "recorded_at": "2026-01-01T00:00:00Z",
            "valid_from": "2026-01-01T00:00:00Z",
        },
    )
    current_2 = _make_match(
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
    # Default mode queries limit=2 first, then backfills 3x (2 * 3 = 6) only when non-current matches are filtered out.
    assert source.fts_limits == [2, 6, 5]
    assert default_ids == ["ctx-current-1", "ctx-current-2"]
    assert "ctx-superseded" in explicit_ids
    assert "ctx-expired" in explicit_ids
    assert "ctx-future" in explicit_ids


# ---------------------------------------------------------------------------
# 4. D4 — AUTO 2-Hop Hidden Bridge 0-Leak
# ---------------------------------------------------------------------------


class _StaticProjectionReader:
    def __init__(self, projection: ObsidianGraphProjection) -> None:
        self._projection = projection

    async def snapshot(self) -> ObsidianGraphProjection:
        return self._projection


class _TwoHopSelector(IObsidianGraphCandidateSelectionComputeProvider):
    def __init__(self, *, bridge_id: str, target_id: str) -> None:
        self._bridge_id = bridge_id
        self._target_id = target_id

    @property
    def authority(self) -> str:
        return "test"

    def select_candidates(
        self,
        projection: ObsidianGraphProjection,
        requests: tuple[ObsidianGraphTraversalRequest, ...],
        primary_note_ids: tuple[str, ...],
        query: str,
        max_candidates: int,
        min_shared_trigrams: int,
    ) -> ObsidianGraphCandidateSelectionResult:
        del projection, primary_note_ids, query, max_candidates, min_shared_trigrams
        return ObsidianGraphCandidateSelectionResult(
            traversals=(
                ObsidianGraphTraversalResult(
                    request_id=requests[0].request_id,
                    start_note_id="primary-a",
                    start_found=True,
                    visits=(
                        ObsidianGraphTraversalVisit(note_id="primary-a", depth=0),
                        ObsidianGraphTraversalVisit(note_id=self._bridge_id, depth=1),
                        ObsidianGraphTraversalVisit(note_id=self._target_id, depth=2),
                    ),
                    truncated=False,
                ),
            ),
            candidates=(
                ObsidianGraphSelectedCandidate(
                    note_id=self._target_id,
                    min_depth=2,
                    seed_support=1,
                    shared_title_trigrams=8,
                    title_trigram_union=10,
                    path_hops=(
                        ObsidianGraphCandidatePathHop(
                            edge_id="edge-seed-bridge",
                            source_note_id="primary-a",
                            target_note_id=self._bridge_id,
                            relation="wikilink",
                            direction=ObsidianGraphTraversalDirection.OUTGOING,
                            depth=1,
                        ),
                        ObsidianGraphCandidatePathHop(
                            edge_id="edge-bridge-target",
                            source_note_id=self._bridge_id,
                            target_note_id=self._target_id,
                            relation="wikilink",
                            direction=ObsidianGraphTraversalDirection.OUTGOING,
                            depth=2,
                        ),
                    ),
                ),
            ),
            primary_title_relevance=(
                ObsidianGraphTitleRelevance(
                    note_id="primary-a",
                    shared_title_trigrams=2,
                    title_trigram_union=10,
                ),
            ),
        )


def test_d4_auto_two_hop_hidden_bridge_drops_target_with_zero_leak() -> None:
    hidden_bridge_id = "secret-bridge"
    hidden_bridge_title = "Confidential Other Project Bridge"
    projection = ObsidianGraphProjection(
        nodes=(
            ObsidianGraphProjectionNode(
                note_id="primary-a",
                relative_path="Alexandria/Contexts/Primary A.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="Primary A",
                status="active",
                project="alpha",
            ),
            ObsidianGraphProjectionNode(
                note_id=hidden_bridge_id,
                relative_path="Alexandria/Contexts/Secret Bridge.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title=hidden_bridge_title,
                status="active",
                project="secret-other-project",
            ),
            ObsidianGraphProjectionNode(
                note_id="graph-target",
                relative_path="Alexandria/Contexts/Graph Target.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="Graph Target",
                status="active",
                project="alpha",
            ),
        ),
        edges=(),
    )
    # Hydrator hydrates graph-target (visible in alpha) but excludes secret-bridge.
    hydrator = _RecordingHydrator(visible_ids=frozenset({"graph-target"}))
    service = ContextGraphCandidateExpansionService(
        projection_reader=cast(
            IObsidianGraphProjectionReader, _StaticProjectionReader(projection)
        ),
        selector=_TwoHopSelector(bridge_id=hidden_bridge_id, target_id="graph-target"),
        hydrator=hydrator,
    )
    recall_filter = ContextRecallFilter(
        limit=5,
        kind=None,
        scope_identity=_project_scope("alpha"),
        lifecycle_statuses=None,
    )
    seed_match = _make_match(
        "primary-a",
        title="Primary A",
        project="alpha",
        score=0.9,
        obsidian_note_id="primary-a",
    )

    result = anyio.run(
        service.expand,
        "graph relation target",
        [seed_match],
        recall_filter,
        5,
        2,
    )
    pack_text = build_context_pack("graph relation target", list(result.matches))

    assert [match.context.id for match in result.matches] == ["primary-a"]
    assert result.selected_candidate_count == 1
    assert result.hydrated_candidate_count == 1
    assert result.filtered_candidate_count == 1
    assert result.appended_candidate_count == 0
    assert hydrator.visible_calls == [((hidden_bridge_id,), recall_filter)]
    for match in result.matches:
        assert hidden_bridge_id not in match.context.id
        assert hidden_bridge_title not in match.context.title
        assert hidden_bridge_id not in match.why_retrieved
        assert hidden_bridge_title not in match.why_retrieved
        for evidence in match.graph_evidence:
            evidence_blob = (
                f"{evidence.source_context_id} {evidence.target_context_id} "
                f"{evidence.target_title} {evidence.evidence_ref}"
            )
            assert hidden_bridge_id not in evidence_blob
            assert hidden_bridge_title not in evidence_blob
    assert hidden_bridge_id not in pack_text
    assert hidden_bridge_title not in pack_text


def test_d4_real_postgres_hydrator_blocks_cross_project_hidden_bridge(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[frozenset[str], list[str], int]:
        vault = tmp_path / "vault"
        async with _database() as database, database.session() as session:
            await seed_obsidian_context(
                session,
                vault,
                note_id="primary-a",
                title="Primary Alpha",
                body="# Primary Alpha\n\nAlpha seed.",
                project="alpha",
                scope=ContextScope.PROJECT,
            )
            await seed_obsidian_context(
                session,
                vault,
                note_id="hidden-bridge",
                title="Secret Beta Bridge",
                body="# Secret Beta Bridge\n\nRestricted beta bridge.",
                project="beta",
                scope=ContextScope.PROJECT,
            )
            await seed_obsidian_context(
                session,
                vault,
                note_id="visible-target",
                title="Visible Alpha Target",
                body="# Visible Alpha Target\n\nVisible in alpha.",
                project="alpha",
                scope=ContextScope.PROJECT,
            )

            recall_filter = ContextRecallFilter(
                limit=5,
                kind=None,
                scope_identity=_project_scope("alpha"),
                lifecycle_statuses=None,
            )
            hydrator = ObsidianGraphCandidateHydrator(session=session)
            visible_ids = await hydrator.visible_note_ids(
                ("hidden-bridge", "visible-target"),
                recall_filter,
            )
            projection = ObsidianGraphProjection(
                nodes=(
                    ObsidianGraphProjectionNode(
                        note_id="primary-a",
                        relative_path="Alexandria/Contexts/Primary Alpha.md",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        title="Primary Alpha",
                        status="active",
                        project="alpha",
                    ),
                    ObsidianGraphProjectionNode(
                        note_id="hidden-bridge",
                        relative_path="Alexandria/Contexts/Secret Beta Bridge.md",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        title="Secret Beta Bridge",
                        status="active",
                        project="beta",
                    ),
                    ObsidianGraphProjectionNode(
                        note_id="visible-target",
                        relative_path="Alexandria/Contexts/Visible Alpha Target.md",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        title="Visible Alpha Target",
                        status="active",
                        project="alpha",
                    ),
                ),
                edges=(),
            )
            expansion_service = ContextGraphCandidateExpansionService(
                projection_reader=cast(
                    IObsidianGraphProjectionReader, _StaticProjectionReader(projection)
                ),
                selector=_TwoHopSelector(
                    bridge_id="hidden-bridge",
                    target_id="visible-target",
                ),
                hydrator=hydrator,
            )
            seed_match = _make_match(
                "obsidian:primary-a",
                title="Primary Alpha",
                project="alpha",
                score=0.9,
                obsidian_note_id="primary-a",
            )
            result = await expansion_service.expand(
                "visible alpha target",
                [seed_match],
                recall_filter,
                5,
                2,
            )
            return (
                visible_ids,
                [match.context.id for match in result.matches],
                result.filtered_candidate_count,
            )

    visible_ids, match_ids, filtered_count = anyio.run(scenario)
    assert visible_ids == frozenset({"visible-target"})
    assert match_ids == ["obsidian:primary-a"]
    assert filtered_count == 1


# ---------------------------------------------------------------------------
# 5. C-6 — Defensive AsyncSession.rollback() Across All Recoverable Paths
# ---------------------------------------------------------------------------


class _RaisingExactResolver:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def resolve(
        self,
        selector: RecallExactSelector,
        scope_identity: ScopeIdentity,
    ) -> tuple[ContextSearchMatch, ...]:
        del selector, scope_identity
        raise self._exc


class _RaisingTemporalService:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def recall(
        self, request: MemoryTemporalRecallRequest
    ) -> MemoryTemporalRecallPack:
        del request
        raise self._exc

    async def apply_view(
        self,
        pack: ContextPack,
        request: MemoryTemporalRecallRequest,
    ) -> MemoryTemporalRecallPack:
        del pack, request
        raise self._exc


class _RaisingSearchDiagnostics:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def explain_search(self, **kwargs: object) -> object:
        del kwargs
        raise self._exc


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


def test_c6_session_rollback_on_recoverable_failures_and_never_catches_cancel_or_validation() -> (
    None
):
    async def scenario() -> None:
        rollbacks = 0

        async def rollback() -> None:
            nonlocal rollbacks
            rollbacks += 1

        scope_identity = _project_scope("alexandria")
        request = RecallRequest(
            query="rollback verification",
            project="alexandria",
            selector=RecallExactSelector(note_id="note-1"),
        )

        # (a) RecallStageExecutor.run_stage: DB error rolls back & degrades; Cancelled/Validation propagate.
        stage_exec_db = RecallStageExecutor(
            context_service=cast(
                ContextSearchDiagnosticsPort,
                _RaisingSearchDiagnostics(RuntimeError("db failed")),
            ),
            temporal_recall_service=cast(
                MemoryTemporalRecallService, _empty_temporal_fake()
            ),
            exact_selector_resolver=_ExactEmpty(),
            session_rollback=rollback,
        )
        run_out = await stage_exec_db.run_stage(
            route=RecallRoute.PRIMARY_SEMANTIC,
            query="rollback verification",
            project="alexandria",
            scopes=(ContextScope.PROJECT,),
            request=request,
            strategy=RagStrategy.HYBRID,
        )
        assert run_out.trace.status is RecallStageStatus.FAILED
        assert run_out.trace.degraded is True
        assert rollbacks == 1

        for propagated_exc in (
            asyncio.CancelledError(),
            MemoryContextValidationError("bad input"),
        ):
            stage_exec_prop = RecallStageExecutor(
                context_service=cast(
                    ContextSearchDiagnosticsPort,
                    _RaisingSearchDiagnostics(propagated_exc),
                ),
                temporal_recall_service=cast(
                    MemoryTemporalRecallService, _empty_temporal_fake()
                ),
                exact_selector_resolver=_ExactEmpty(),
                session_rollback=rollback,
            )
            with pytest.raises(type(propagated_exc)):
                await stage_exec_prop.run_stage(
                    route=RecallRoute.PRIMARY_SEMANTIC,
                    query="rollback verification",
                    project="alexandria",
                    scopes=(ContextScope.PROJECT,),
                    request=request,
                    strategy=RagStrategy.HYBRID,
                )
        assert rollbacks == 1

        # (b) RecallStageExecutor.resolve_exact: both resolver error & temporal error roll back.
        exact_resolver_fail = RecallStageExecutor(
            context_service=cast(
                ContextSearchDiagnosticsPort,
                _SearchFake(lambda _s, _p: []),
            ),
            temporal_recall_service=cast(
                MemoryTemporalRecallService, _empty_temporal_fake()
            ),
            exact_selector_resolver=_RaisingExactResolver(RuntimeError("exact db err")),
            session_rollback=rollback,
        )
        exact_out = await exact_resolver_fail.resolve_exact(request, scope_identity)
        assert exact_out.trace.status is RecallStageStatus.FAILED
        assert exact_out.trace.degraded is True
        assert rollbacks == 2

        exact_temporal_fail = RecallStageExecutor(
            context_service=cast(
                ContextSearchDiagnosticsPort,
                _SearchFake(lambda _s, _p: []),
            ),
            temporal_recall_service=cast(
                MemoryTemporalRecallService,
                _RaisingTemporalService(RuntimeError("temporal db err")),
            ),
            exact_selector_resolver=_ExactOne(_make_match("exact-1")),
            session_rollback=rollback,
        )
        exact_temp_out = await exact_temporal_fail.resolve_exact(
            request, scope_identity
        )
        assert exact_temp_out.trace.degraded is True
        assert len(exact_temp_out.matches) == 1
        assert rollbacks == 3

        for propagated_exc in (
            asyncio.CancelledError(),
            MemoryContextValidationError("bad exact"),
        ):
            exact_prop = RecallStageExecutor(
                context_service=cast(
                    ContextSearchDiagnosticsPort,
                    _SearchFake(lambda _s, _p: []),
                ),
                temporal_recall_service=cast(
                    MemoryTemporalRecallService, _empty_temporal_fake()
                ),
                exact_selector_resolver=_RaisingExactResolver(propagated_exc),
                session_rollback=rollback,
            )
            with pytest.raises(type(propagated_exc)):
                await exact_prop.resolve_exact(request, scope_identity)
        assert rollbacks == 3

        # (c) HistoricalRecallCascade.recall: DB error rolls back; Cancelled/Validation propagate.
        hist_request = RecallRequest(
            query="historical rollback",
            project="alexandria",
            scope_mode=RecallScopeMode.STRICT,
            include_scopes=(ContextScope.PROJECT,),
            as_of=NOW,
        )
        historical_db = HistoricalRecallCascade(
            temporal_recall_service=cast(
                MemoryTemporalRecallService,
                _RaisingTemporalService(RuntimeError("historical db err")),
            ),
            session_rollback=rollback,
        )
        hist_result = await historical_db.recall(
            request=hist_request,
            recall_scopes=(ContextScope.PROJECT,),
            skipped_scopes=(),
        )
        assert hist_result.outcome is RecallOutcome.DEGRADED_SEARCH
        assert rollbacks == 4

        for propagated_exc in (
            asyncio.CancelledError(),
            MemoryContextValidationError("bad historical"),
        ):
            historical_prop = HistoricalRecallCascade(
                temporal_recall_service=cast(
                    MemoryTemporalRecallService,
                    _RaisingTemporalService(propagated_exc),
                ),
                session_rollback=rollback,
            )
            with pytest.raises(type(propagated_exc)):
                await historical_prop.recall(
                    request=hist_request,
                    recall_scopes=(ContextScope.PROJECT,),
                    skipped_scopes=(),
                )
        assert rollbacks == 4

        # (d) ContextSearchExecutor: graph expand + graph enrich DB errors roll back,
        # CancelledError propagates without rollback.
        seed_match = _make_match("ctx-seed", project="alexandria")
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
        exec_res = await executor_db.execute(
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
            collect_trace=False,
        )
        assert [match.context.id for match in exec_res.pack.matches] == ["ctx-seed"]
        assert any("GRAPH_EXPANSION_UNAVAILABLE" in w for w in exec_res.pack.warnings)
        assert any("GRAPH_CONTEXT_UNAVAILABLE" in w for w in exec_res.pack.warnings)
        assert rollbacks == 6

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
                collect_trace=False,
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
                collect_trace=False,
            )
        assert rollbacks == 6

        # (e) ContextSearchService.context_brief: sibling fetch DB error rolls back and
        # still delivers the seed entry; CancelledError propagates without rollback.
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
        assert rollbacks == 7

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
        assert rollbacks == 7

    anyio.run(scenario)


# ---------------------------------------------------------------------------
# 6. D5 — Original-Query Exact Boost, Calibrated Gate & 1x Embed/Health Cache
# ---------------------------------------------------------------------------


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

            # Reduced 2-token variant "alpha beta" from a 4-token original query MUST NOT
            # trigger exact_title boost (+1.0).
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
            # Reduced 2-token variant "gamma delta" from a 4-token original query MUST NOT
            # trigger exact_alias boost (+1.0) or "Matched declared Obsidian alias".
            reduced_alias_matches = await store.search_fts(
                ContextFtsRecall(
                    query="gamma delta",
                    original_query="gamma delta epsilon zeta",
                    recall_filter=recall_filter,
                )
            )
            # Full original_query == "gamma delta" DOES trigger +1.0 alias boost & alias
            # reason even when executing a reduced fallback variant "gamma".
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


def test_d5_calibrated_confidence_gate_boundaries() -> None:
    async def run_case(
        match: ContextSearchMatch | None,
        *,
        exact: bool = False,
    ) -> RecallOutcome:
        if exact and match is not None:
            service = RecallService(
                context_service=cast(
                    ContextSearchDiagnosticsPort,
                    _SearchFake(lambda _s, _p: []),
                ),
                temporal_recall_service=cast(
                    MemoryTemporalRecallService, _empty_temporal_fake()
                ),
                exact_selector_resolver=_ExactOne(match),
            )
            res = await service.recall(
                RecallRequest(
                    query="exact boundary",
                    project="primary",
                    selector=RecallExactSelector(note_id=match.context.id),
                )
            )
            return res.outcome
        search = _SearchFake(
            lambda _strategy, project: (
                [match] if (match is not None and project == "primary") else []
            )
        )
        service = RecallService(
            context_service=cast(ContextSearchDiagnosticsPort, search),
            temporal_recall_service=cast(
                MemoryTemporalRecallService, _empty_temporal_fake()
            ),
            exact_selector_resolver=_ExactEmpty(),
        )
        res = await service.recall(
            RecallRequest(
                query="gate calibration",
                project="primary",
                scope_mode=RecallScopeMode.STRICT,
                include_scopes=(ContextScope.PROJECT,),
            )
        )
        return res.outcome

    async def scenario() -> dict[str, RecallOutcome]:
        return {
            "vector_below_gate": await run_case(
                _make_match(
                    "vec-neg",
                    project="primary",
                    score=0.948,
                    fts_score=None,
                    vector_score=0.948,
                )
            ),
            "vector_at_gate": await run_case(
                _make_match(
                    "vec-pos",
                    project="primary",
                    score=VECTOR_GATE_THRESHOLD,
                    fts_score=None,
                    vector_score=VECTOR_GATE_THRESHOLD,
                )
            ),
            "fts_below_gate": await run_case(
                _make_match(
                    "fts-neg",
                    project="primary",
                    score=0.139,
                    fts_score=0.139,
                    vector_score=None,
                )
            ),
            "fts_at_gate": await run_case(
                _make_match(
                    "fts-pos",
                    project="primary",
                    score=FTS_GATE_THRESHOLD,
                    fts_score=FTS_GATE_THRESHOLD,
                    vector_score=None,
                )
            ),
            "exact_selector": await run_case(
                _make_match(
                    "exact-hit",
                    project="primary",
                    score=0.0,
                    fts_score=None,
                    vector_score=None,
                ),
                exact=True,
            ),
        }

    outcomes = anyio.run(scenario)
    assert outcomes["vector_below_gate"] is RecallOutcome.NO_CONFIDENT_MATCH
    assert outcomes["vector_at_gate"] is RecallOutcome.MATCHED
    assert outcomes["fts_below_gate"] is RecallOutcome.NO_CONFIDENT_MATCH
    assert outcomes["fts_at_gate"] is RecallOutcome.MATCHED
    assert outcomes["exact_selector"] is RecallOutcome.MATCHED


class _CountingEmbeddingProvider(KeywordEmbeddingProvider):
    def __init__(self) -> None:
        self.embed_query_calls = 0

    def embed_query(self, text: str) -> list[float]:
        self.embed_query_calls += 1
        return super().embed_query(text)


class _CountingSearchSource(_StubSearchSource):
    def __init__(self) -> None:
        super().__init__(matches=())
        self.index_status_calls = 0
        self.vector_calls = 0

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        del recall
        self.vector_calls += 1
        return []

    async def embedding_index_status(
        self,
        *,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
    ) -> RagHealthState:
        del model_name, dimensions, fingerprint_key
        self.index_status_calls += 1
        return RagHealthState.HEALTHY


def test_d5_recall_caches_query_embedding_and_index_health_once_across_stages() -> None:
    provider = _CountingEmbeddingProvider()
    source = _CountingSearchSource()
    kernel = TestContextRetrievalKernelProvider()
    embedding = ContextEmbeddingService(
        provider=provider,
        vector_retrieval_enabled=True,
        search_sources=[source],
        retrieval_kernel_provider=kernel,
    )
    search_service = ContextSearchService(
        search_sources=[source],
        embedding_service=embedding,
        retrieval_kernel_provider=kernel,
    )
    recall_service = RecallService(
        context_service=search_service,
        temporal_recall_service=MemoryTemporalRecallService(search_service),
        exact_selector_resolver=_ExactEmpty(),
    )

    async def scenario() -> RecallOutcome:
        result = await recall_service.recall(
            RecallRequest(
                query="semantic cascade cache check",
                project="proj-primary",
                related_projects=("proj-related",),
                scope_mode=RecallScopeMode.AUTO,
            )
        )
        return result.outcome

    outcome = anyio.run(scenario)
    assert outcome is RecallOutcome.SEARCH_EXHAUSTED
    # PRIMARY -> RELATED -> GLOBAL executed 3 vector searches, yet only 1 embed + 1 health probe.
    assert source.vector_calls == 3
    assert provider.embed_query_calls == 1
    assert source.index_status_calls == 1


# ---------------------------------------------------------------------------
# 7. Phase 1c (A-1) — Fenced Single-SELECT Stitching, 9-Branch SQL & Subgraph Parity
# ---------------------------------------------------------------------------


def test_phase1c_real_postgres_fenced_sibling_stitching_and_concurrent_reindex(
    tmp_path: Path,
) -> None:
    native_kernel = create_native_context_retrieval_kernel_provider()
    assert native_kernel.authority == "rust"

    # Direct Rust 2-pass cap verification: max_chunks_per_context=2 caps 3-chunk stitching.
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

            # Replace chunks with deterministic 3-chunk layouts sharing one generation_ts.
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

            # (1) Generous budget stitches seed ± 1 in chunk_index order (0, 1, 2).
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

            # (2) Diversity floor & 40% share cap (byte_budget=1500 -> share_cap=600):
            # alpha seed (320B) + alpha next (250B) = 570B <= 600B (+1 wins tie-break),
            # alpha prev (250B) blocked (820B > 600B); beta seed (320B) protected by Pass 1
            # diversity floor (not starved by alpha) and its 300B siblings blocked (>600B).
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

            # (3) Composite SHA-256 hash suppresses unchanged stitched entry on repeat call.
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

            # (4) Editing chunk +1 invalidates composite suppression -> re-delivered as CHANGED.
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

            # (5) Fail-closed generation fence on simulated concurrent reindex:
            # mismatched seed UUID, mismatched seed content_hash, and skewed neighbor created_at.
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
            # Add a whitespace-only chunk with NULL embedding on the visible note.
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
                    embedding_model=None,
                    embedding_dimensions=None,
                    embedding_fingerprint_key=None,
                    created_at=NOW,
                )
            )
            # Mark archived file's chunk explicitly NULL and visible non-empty chunk matching.
            await session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == visible_chunk_id)
                .values(
                    embedding=valid_vec,
                    embedding_model=target_model,
                    embedding_dimensions=target_dims,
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

            # Verify every one of the 9 union_all branches returns REINDEX_REQUIRED.
            nine_branch_mutations: list[tuple[str, dict[str, object]]] = [
                ("fp_null", {"embedding_fingerprint_key": None}),
                ("fp_lt", {"embedding_fingerprint_key": "fp-aaa"}),
                ("fp_gt", {"embedding_fingerprint_key": "fp-zzz"}),
                ("model_null", {"embedding_model": None}),
                ("model_lt", {"embedding_model": "model-aaa"}),
                ("model_gt", {"embedding_model": "model-zzz"}),
                (
                    "dims_null",
                    {"embedding_model": target_model, "embedding_dimensions": None},
                ),
                (
                    "dims_lt",
                    {
                        "embedding_model": target_model,
                        "embedding_dimensions": target_dims - 1,
                    },
                ),
                (
                    "dims_gt",
                    {
                        "embedding_model": target_model,
                        "embedding_dimensions": target_dims + 1,
                    },
                ),
            ]
            for label, mutation in nine_branch_mutations:
                await session.execute(
                    update(ObsidianChunkORM)
                    .where(ObsidianChunkORM.id == visible_chunk_id)
                    .values(
                        embedding=valid_vec,
                        embedding_model=target_model,
                        embedding_dimensions=target_dims,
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

            # Restore matching values -> back to HEALTHY.
            await session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == visible_chunk_id)
                .values(
                    embedding=valid_vec,
                    embedding_model=target_model,
                    embedding_dimensions=target_dims,
                    embedding_fingerprint_key=target_fp,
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
