"""Focused regression tests for the high-level recall cascade."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import cast

import anyio
import pytest
from sqlalchemy.exc import OperationalError
from tests.memory.context_embedding_test_providers import KeywordEmbeddingProvider
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.context_pack import select_pack_matches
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
from app.memory.domain.entities.recall import RecallResult
from app.memory.domain.entities.temporal_recall_entities import (
    MemoryTemporalRecallMatch,
    MemoryTemporalRecallPack,
    MemoryTemporalState,
)
from app.memory.domain.event_enum.context_enums import (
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
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.types.extra_types import JSONObject

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)


class _SearchFake:
    """Typed fake for the existing Context search authority."""

    def __init__(
        self,
        result: Callable[[RagStrategy, str | None], list[ContextSearchMatch]],
        *,
        degraded_vector: bool = False,
    ) -> None:
        self._result = result
        self._degraded_vector = degraded_vector
        self.calls: list[tuple[RagStrategy, str | None, tuple[ContextScope, ...]]] = []
        self.render_pack_calls: list[bool] = []

    async def search(
        self,
        *,
        query: str,
        strategy: RagStrategy,
        limit: int,
        project: str | None,
        kind: ContextKind | None,
        include_scopes: list[ContextScope],
        workspace_id: str | None,
        agent_id: str | None,
        user_id: str | None,
        session_id: str | None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None,
        render_pack: bool = True,
    ) -> ContextPack:
        _ = (
            kind,
            limit,
            workspace_id,
            agent_id,
            user_id,
            session_id,
            include_lifecycle_statuses,
        )
        self.calls.append((strategy, project, tuple(include_scopes)))
        self.render_pack_calls.append(render_pack)
        matches = self._result(strategy, project)
        effective_strategy = (
            RagStrategy.FTS_ONLY
            if self._degraded_vector
            and strategy in {RagStrategy.VECTOR_ONLY, RagStrategy.HYBRID}
            else strategy
        )
        return ContextPack(
            query=query,
            strategy=strategy,
            effective_strategy=effective_strategy,
            warnings=(
                ("Vector retrieval degraded; using FTS_ONLY.",)
                if effective_strategy is RagStrategy.FTS_ONLY
                and strategy in {RagStrategy.VECTOR_ONLY, RagStrategy.HYBRID}
                else ()
            ),
            recall_scopes=tuple(include_scopes),
            matches=tuple(matches),
            context_pack="",
        )


class _TemporalFake:
    """Typed fake for the existing temporal recall authority."""

    def __init__(self, pack: MemoryTemporalRecallPack) -> None:
        self.pack = pack
        self.requests: list[MemoryTemporalRecallRequest] = []
        self.view_requests: list[MemoryTemporalRecallRequest] = []
        self.view_render_packs: list[bool] = []

    async def recall(
        self, request: MemoryTemporalRecallRequest
    ) -> MemoryTemporalRecallPack:
        self.requests.append(request)
        return self.pack

    async def apply_view(
        self,
        pack: ContextPack,
        request: MemoryTemporalRecallRequest,
        render_pack: bool = True,
    ) -> MemoryTemporalRecallPack:
        self.view_requests.append(request)
        self.view_render_packs.append(render_pack)
        return MemoryTemporalRecallPack(
            query=pack.query,
            mode=request.mode,
            as_of=request.as_of,
            strategy=pack.strategy,
            effective_strategy=pack.effective_strategy,
            warnings=pack.warnings,
            recall_scopes=pack.recall_scopes,
            matches=tuple(
                MemoryTemporalRecallMatch(
                    match=match,
                    temporal_state=None,
                    is_current=True,
                )
                for match in pack.matches
            ),
            context_pack=(pack.context_pack if render_pack else ""),
        )


class _ExactEmpty:
    """Typed exact selector fake for non-selector cascade tests."""

    async def resolve(
        self,
        selector: RecallExactSelector,
        scope_identity: ScopeIdentity,
    ) -> tuple[ContextSearchMatch, ...]:
        del selector, scope_identity
        return ()


class _ExactOne:
    """Typed exact selector fake returning one source-backed Context match."""

    def __init__(self, match: ContextSearchMatch) -> None:
        self.match = match

    async def resolve(
        self,
        selector: RecallExactSelector,
        scope_identity: ScopeIdentity,
    ) -> tuple[ContextSearchMatch, ...]:
        del selector, scope_identity
        return (self.match,)


class _TemporalFailure:
    """Typed temporal collaborator failure used for exact-read degradation proof."""

    async def apply_view(
        self,
        pack: ContextPack,
        request: MemoryTemporalRecallRequest,
        render_pack: bool = True,
    ) -> MemoryTemporalRecallPack:
        del pack, request, render_pack
        raise RuntimeError("temporal projection unavailable")

    async def recall(
        self,
        request: MemoryTemporalRecallRequest,
    ) -> MemoryTemporalRecallPack:
        del request
        raise RuntimeError("temporal projection unavailable")


def _match(
    context_id: str,
    *,
    project: str | None = "primary",
    scope: ContextScope | None = None,
    score: float = 0.8,
    fts_score: float | None = 0.8,
    vector_score: float | None = None,
    chunk_index: int = 0,
) -> ContextSearchMatch:
    resolved_scope = scope or (ContextScope.PROJECT if project else ContextScope.GLOBAL)
    context = ContextRecord(
        id=context_id,
        kind=ContextKind.MEMORY,
        title=f"Memory {context_id}",
        summary="A durable memory.",
        content="A durable memory body.",
        content_format=ContextContentFormat.MARKDOWN,
        project=project,
        scope=resolved_scope,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        visibility=resolved_scope,
        source_agent="test",
        source_type=ContextSourceType.AGENT,
        importance=ContextImportance.MEDIUM,
        tags=(),
        status=ContextStorageStatus.SAVED,
        quality_score=100,
        warnings=(),
        restore_prompt=None,
        context_metadata={
            "lifecycle_status": "CURRENT",
            "source_revision": "source-1",
            "index_revision": "index-1",
        },
        created_at=NOW,
        updated_at=NOW,
        last_accessed_at=None,
        expires_at=None,
        archived_at=None,
        access_count=0,
        is_archived=False,
    )
    chunk_suffix = f"-{chunk_index}" if chunk_index else ""
    return ContextSearchMatch(
        context=context,
        chunk=ContextChunkRecord(
            id=f"chunk-{context_id}{chunk_suffix}",
            context_id=context_id,
            chunk_index=chunk_index,
            heading="Current",
            content=context.content,
            token_count=4,
            content_hash=f"hash-{context_id}{chunk_suffix}",
            chunk_metadata={},
            created_at=NOW,
        ),
        score=score,
        fts_score=fts_score,
        vector_score=vector_score,
        why_retrieved="test evidence",
    )


def _service(
    search: _SearchFake,
    temporal: _TemporalFake | None = None,
) -> RecallService:
    temporal_service = temporal or _TemporalFake(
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
    return RecallService(
        cast(ContextTemporalSearchPort, search),
        temporal_recall_service=cast(MemoryTemporalRecallService, temporal_service),
        exact_selector_resolver=_ExactEmpty(),
    )


def test_auto_skips_unavailable_identity_lanes_and_strict_rejects_missing_identity() -> (
    None
):
    search = _SearchFake(lambda _strategy, _project: [])
    service = _service(search)

    async def scenario() -> None:
        auto = await service.recall(RecallRequest(query="missing identity"))
        assert auto.outcome is RecallOutcome.SEARCH_EXHAUSTED
        assert "PROJECT:identity_unavailable" in auto.trace.skipped_scopes
        assert "USER:identity_unavailable" in auto.trace.skipped_scopes
        with pytest.raises(MemoryContextValidationError, match="MISSING_PROJECT"):
            await service.recall(
                RecallRequest(
                    query="strict project",
                    scope_mode=RecallScopeMode.STRICT,
                    include_scopes=(ContextScope.PROJECT,),
                )
            )

    anyio.run(scenario)
    assert search.calls
    assert all(ContextScope.PROJECT not in call[2] for call in search.calls)


def test_semantic_lane_is_attempted_after_empty_fts() -> None:
    semantic = _match("semantic", score=0.96, fts_score=None, vector_score=0.96)
    search = _SearchFake(
        lambda strategy, _project: [semantic] if strategy is RagStrategy.HYBRID else []
    )

    async def scenario() -> RecallResult:
        return await _service(search).recall(
            RecallRequest(query="paraphrased explanation", project="primary")
        )

    result = anyio.run(scenario)
    assert result.outcome is RecallOutcome.MATCHED
    assert [call[0] for call in search.calls] == [RagStrategy.HYBRID]
    assert result.trace.stages[1].route is RecallRoute.PRIMARY_SEMANTIC


def test_related_project_expansion_is_bounded_and_reports_affinity() -> None:
    related = _match("related", project="forge", score=0.85)

    def result(strategy: RagStrategy, project: str | None) -> list[ContextSearchMatch]:
        return [related] if project == "forge" else []

    search = _SearchFake(result)

    async def scenario() -> RecallResult:
        return await _service(search).recall(
            RecallRequest(
                query="defect evidence",
                project="alexandria",
                related_projects=("forge", "unused-1", "unused-2", "unused-3"),
            )
        )

    result_value = anyio.run(scenario)
    assert result_value.outcome is RecallOutcome.MATCHED
    assert result_value.matches[0].provenance.project_affinity.value == "RELATED"
    assert "forge" in [call[1] for call in search.calls]
    assert "unused-1" not in [call[1] for call in search.calls]
    assert "unused-3" not in [call[1] for call in search.calls]

    with pytest.raises(MemoryContextValidationError, match="at most 4"):
        anyio.run(
            lambda: _service(search).recall(
                RecallRequest(
                    query="bounded",
                    related_projects=("a", "b", "c", "d", "e"),
                )
            )
        )


def test_failure_outcome_is_degraded_and_does_not_raise_as_success() -> None:
    def fail(_strategy: RagStrategy, _project: str | None) -> list[ContextSearchMatch]:
        raise RuntimeError("vector unavailable")

    search = _SearchFake(fail)

    async def scenario() -> RecallResult:
        return await _service(search).recall(
            RecallRequest(query="degraded retrieval", project="primary")
        )

    result = anyio.run(scenario)
    assert result.outcome is RecallOutcome.DEGRADED_SEARCH
    assert result.trace.degraded_subsystems
    assert result.warnings


def test_empty_fts_vector_only_fallback_reports_vector_degradation() -> None:
    search = _SearchFake(
        lambda _strategy, _project: [],
        degraded_vector=True,
    )

    async def scenario() -> RecallResult:
        return await _service(search).recall(
            RecallRequest(query="degraded vector", project="primary")
        )

    result = anyio.run(scenario)
    semantic_stage = next(
        stage
        for stage in result.trace.stages
        if stage.route is RecallRoute.PRIMARY_SEMANTIC
    )
    assert result.outcome is RecallOutcome.DEGRADED_SEARCH
    assert semantic_stage.effective_strategy is RagStrategy.FTS_ONLY
    assert semantic_stage.degraded is True


def test_historical_recall_uses_temporal_authority_and_history_lifecycle_filter() -> (
    None
):
    historical_match = _match("old", project="primary", score=0.9)
    state = MemoryTemporalState(
        context_id="old",
        recorded_at=NOW,
        observed_at=NOW,
        valid_from=NOW,
        valid_to=None,
        is_current=False,
    )
    temporal = _TemporalFake(
        MemoryTemporalRecallPack(
            query="old architecture",
            mode=MemoryTemporalRecallMode.HISTORICAL,
            as_of=NOW,
            strategy=RagStrategy.HYBRID,
            effective_strategy=RagStrategy.HYBRID,
            warnings=(),
            recall_scopes=(ContextScope.PROJECT,),
            matches=(
                MemoryTemporalRecallMatch(
                    match=historical_match,
                    temporal_state=state,
                    is_current=False,
                ),
            ),
            context_pack="historical",
        )
    )
    search = _SearchFake(lambda _strategy, _project: [])

    async def scenario() -> RecallResult:
        return await _service(search, temporal).recall(
            RecallRequest(
                query="old architecture",
                project="primary",
                as_of=NOW,
            )
        )

    result = anyio.run(scenario)
    assert result.outcome is RecallOutcome.MATCHED
    assert not search.calls
    assert temporal.requests[0].mode is MemoryTemporalRecallMode.HISTORICAL
    assert (
        ContextRecallLifecycleStatus.SUPERSEDED
        in temporal.requests[0].include_lifecycle_statuses
    )


def test_exact_source_survives_optional_temporal_projection_failure() -> None:
    match = _match("exact-source")
    search = _SearchFake(lambda _strategy, _project: [])
    service = RecallService(
        cast(ContextTemporalSearchPort, search),
        temporal_recall_service=cast(MemoryTemporalRecallService, _TemporalFailure()),
        exact_selector_resolver=_ExactOne(match),
    )

    async def scenario() -> RecallResult:
        return await service.recall(
            RecallRequest(
                query="exact source",
                project="primary",
                selector=RecallExactSelector(note_id="exact-source"),
            )
        )

    result = anyio.run(scenario)
    assert result.outcome is RecallOutcome.MATCHED
    assert result.trace.degraded_subsystems == ("exact_source",)
    assert result.matches[0].provenance.temporal_eligible is None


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


def test_d1_recall_preserves_rust_rrf_rank_promotes_confident_fallback_and_pack_keeps_order() -> (
    None
):
    rrf_rank_1 = with_provenance(
        _match(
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
        _match(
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

    primary_noise = with_provenance(
        _match(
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
        _match(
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
        _match(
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

    low_score_first = _match("ctx-first", score=0.02, chunk_index=0)
    high_score_second = _match("ctx-second", score=0.99, chunk_index=0)
    dup_first_higher_score = _match("ctx-first", score=0.95, chunk_index=1)

    selected = select_pack_matches(
        [low_score_first, high_score_second, dup_first_higher_score]
    )
    assert [match.context.id for match in selected] == ["ctx-first", "ctx-second"]
    assert selected[0].chunk.id == low_score_first.chunk.id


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
        render_pack: bool = True,
    ) -> MemoryTemporalRecallPack:
        del pack, request, render_pack
        raise self._exc


class _RaisingSearchDiagnostics:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def search(self, **kwargs: object) -> ContextPack:
        del kwargs
        raise self._exc


def test_c6_recall_stage_and_historical_session_rollback_on_recoverable_failures() -> (
    None
):
    async def scenario() -> None:
        rollbacks = 0

        async def rollback() -> None:
            nonlocal rollbacks
            rollbacks += 1

        scope_identity = validated_scope_identity(
            include_scopes=(ContextScope.PROJECT,),
            project="alexandria",
            workspace_id=None,
            agent_id=None,
            user_id=None,
            session_id=None,
        )
        request = RecallRequest(
            query="rollback verification",
            project="alexandria",
            selector=RecallExactSelector(note_id="note-1"),
        )

        stage_exec_db = RecallStageExecutor(
            context_service=cast(
                ContextTemporalSearchPort,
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
                    ContextTemporalSearchPort,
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

        exact_resolver_fail = RecallStageExecutor(
            context_service=cast(
                ContextTemporalSearchPort,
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
                ContextTemporalSearchPort,
                _SearchFake(lambda _s, _p: []),
            ),
            temporal_recall_service=cast(
                MemoryTemporalRecallService,
                _RaisingTemporalService(RuntimeError("temporal db err")),
            ),
            exact_selector_resolver=_ExactOne(_match("exact-1", project="alexandria")),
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
                    ContextTemporalSearchPort,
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

    anyio.run(scenario)


def test_d5_calibrated_confidence_gate_boundaries() -> None:
    async def run_case(
        match: ContextSearchMatch | None,
        *,
        exact: bool = False,
    ) -> RecallOutcome:
        if exact and match is not None:
            service = RecallService(
                context_service=cast(
                    ContextTemporalSearchPort,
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
            context_service=cast(ContextTemporalSearchPort, search),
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
                _match(
                    "vec-neg",
                    project="primary",
                    score=0.948,
                    fts_score=None,
                    vector_score=0.948,
                )
            ),
            "vector_at_gate": await run_case(
                _match(
                    "vec-pos",
                    project="primary",
                    score=VECTOR_GATE_THRESHOLD,
                    fts_score=None,
                    vector_score=VECTOR_GATE_THRESHOLD,
                )
            ),
            "fts_below_gate": await run_case(
                _match(
                    "fts-neg",
                    project="primary",
                    score=0.139,
                    fts_score=0.139,
                    vector_score=None,
                )
            ),
            "fts_at_gate": await run_case(
                _match(
                    "fts-pos",
                    project="primary",
                    score=FTS_GATE_THRESHOLD,
                    fts_score=FTS_GATE_THRESHOLD,
                    vector_score=None,
                )
            ),
            "exact_selector": await run_case(
                _match(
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


class _CountingSearchSource(IContextSearchSource):
    def __init__(self) -> None:
        self.index_status_calls = 0
        self.vector_calls = 0

    async def search_fts(self, recall: ContextFtsRecall) -> list[ContextSearchMatch]:
        del recall
        return []

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        del recall
        self.vector_calls += 1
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
        self.index_status_calls += 1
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

    async def scenario() -> RecallResult:
        return await recall_service.recall(
            RecallRequest(
                query="semantic cascade cache check",
                project="proj-primary",
                related_projects=("proj-related",),
                scope_mode=RecallScopeMode.AUTO,
            )
        )

    result = anyio.run(scenario)
    assert result.outcome is RecallOutcome.SEARCH_EXHAUSTED
    assert source.vector_calls == 2
    assert provider.embed_query_calls == 1
    assert source.index_status_calls == 1
    assert any(
        stage.route is RecallRoute.GLOBAL_SEMANTIC
        and stage.status is RecallStageStatus.SKIPPED
        and stage.reason == "covered_by_prior_stage"
        for stage in result.trace.stages
    )


def test_recall_deduplicates_overlapping_project_and_global_stages() -> None:
    """Overlapping related-project and global-only stages should not re-query."""
    search = _SearchFake(lambda _strategy, _project: [])
    service = _service(search)

    async def scenario() -> tuple[
        RecallResult, RecallResult, RecallResult, RecallResult
    ]:
        global_only = await service.recall(
            RecallRequest(
                query="global only query",
                project=None,
                scope_mode=RecallScopeMode.AUTO,
            )
        )
        overlapping_related = await service.recall(
            RecallRequest(
                query="overlapping related project",
                project="alexandria",
                related_projects=("alexandria", "forge"),
                scope_mode=RecallScopeMode.STRICT,
                include_scopes=(ContextScope.PROJECT,),
            )
        )
        strict_global_with_project = await service.recall(
            RecallRequest(
                query="strict global with project",
                project="Heterarchy",
                scope_mode=RecallScopeMode.STRICT,
                include_scopes=(ContextScope.GLOBAL,),
            )
        )
        auto_primary_and_related = await service.recall(
            RecallRequest(
                query="auto primary and related",
                project="alexandria",
                related_projects=("forge",),
                scope_mode=RecallScopeMode.AUTO,
            )
        )
        return (
            global_only,
            overlapping_related,
            strict_global_with_project,
            auto_primary_and_related,
        )

    (
        global_only,
        overlapping_related,
        strict_global_with_project,
        auto_primary_and_related,
    ) = anyio.run(scenario)

    assert global_only.trace.search_call_count == 1
    assert any(
        stage.route is RecallRoute.GLOBAL_SEMANTIC
        and stage.status is RecallStageStatus.SKIPPED
        and stage.reason == "covered_by_prior_stage"
        for stage in global_only.trace.stages
    )
    assert overlapping_related.trace.search_call_count == 2
    assert any(
        stage.route is RecallRoute.RELATED_PROJECT_SEMANTIC
        and stage.project == "alexandria"
        and stage.status is RecallStageStatus.SKIPPED
        and stage.reason == "covered_by_prior_stage"
        for stage in overlapping_related.trace.stages
    )
    assert strict_global_with_project.trace.search_call_count == 1
    assert any(
        stage.route is RecallRoute.GLOBAL_SEMANTIC
        and stage.status is RecallStageStatus.SKIPPED
        and stage.reason == "covered_by_prior_stage"
        for stage in strict_global_with_project.trace.stages
    )
    assert auto_primary_and_related.trace.search_call_count == 2
    assert any(
        stage.route is RecallRoute.GLOBAL_SEMANTIC
        and stage.status is RecallStageStatus.SKIPPED
        and stage.project is None
        and stage.effective_strategy is None
        and stage.reason == "covered_by_prior_stage"
        for stage in auto_primary_and_related.trace.stages
    )
    assert search.calls == [
        (RagStrategy.HYBRID, None, (ContextScope.GLOBAL,)),
        (RagStrategy.HYBRID, "alexandria", (ContextScope.PROJECT,)),
        (RagStrategy.HYBRID, "forge", (ContextScope.PROJECT,)),
        (RagStrategy.HYBRID, "Heterarchy", (ContextScope.GLOBAL,)),
        (
            RagStrategy.HYBRID,
            "alexandria",
            (ContextScope.PROJECT, ContextScope.GLOBAL),
        ),
        (RagStrategy.HYBRID, "forge", (ContextScope.PROJECT,)),
    ]


def test_recall_caches_failed_index_health_probe_within_request_scope() -> None:
    """A failing SQL index-status probe must not repeat across fallback stages."""

    class _FailingHealthSource(_CountingSearchSource):
        async def embedding_index_status(
            self,
            *,
            model_name: str,
            dimensions: int,
            fingerprint_key: str,
        ) -> RagHealthState:
            del model_name, dimensions, fingerprint_key
            self.index_status_calls += 1
            raise OperationalError("SELECT 1", {}, Exception("db unreachable"))

    provider = _CountingEmbeddingProvider()
    source = _FailingHealthSource()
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

    result = anyio.run(
        recall_service.recall,
        RecallRequest(
            query="degraded health cache check",
            project="proj-primary",
            related_projects=("proj-related",),
            scope_mode=RecallScopeMode.AUTO,
        ),
    )

    assert result.outcome is RecallOutcome.DEGRADED_SEARCH
    assert source.index_status_calls == 1
    assert source.vector_calls == 0
    assert provider.embed_query_calls == 0


def test_historical_cascade_deduplicates_identical_scope_lanes() -> None:
    """Historical recall should not re-query identical (project, scopes) lanes."""
    temporal = _empty_temporal_fake()
    historical = HistoricalRecallCascade(
        temporal_recall_service=cast(MemoryTemporalRecallService, temporal),
    )

    async def scenario() -> tuple[
        RecallResult, RecallResult, RecallResult, RecallResult
    ]:
        global_only = await historical.recall(
            request=RecallRequest(
                query="historical global",
                project=None,
                scope_mode=RecallScopeMode.AUTO,
                as_of=NOW,
            ),
            recall_scopes=(ContextScope.GLOBAL,),
            skipped_scopes=(),
        )
        strict_global = await historical.recall(
            request=RecallRequest(
                query="historical strict global",
                project=None,
                related_projects=("forge",),
                scope_mode=RecallScopeMode.STRICT,
                include_scopes=(ContextScope.GLOBAL,),
                as_of=NOW,
            ),
            recall_scopes=(ContextScope.GLOBAL,),
            skipped_scopes=(),
        )
        strict_global_with_project = await historical.recall(
            request=RecallRequest(
                query="historical strict global with project",
                project="Heterarchy",
                scope_mode=RecallScopeMode.STRICT,
                include_scopes=(ContextScope.GLOBAL,),
                as_of=NOW,
            ),
            recall_scopes=(ContextScope.GLOBAL,),
            skipped_scopes=(),
        )
        auto_with_related = await historical.recall(
            request=RecallRequest(
                query="historical auto with related",
                project="Heterarchy",
                related_projects=("forge",),
                scope_mode=RecallScopeMode.AUTO,
                as_of=NOW,
            ),
            recall_scopes=(ContextScope.PROJECT, ContextScope.GLOBAL),
            skipped_scopes=(),
        )
        return (
            global_only,
            strict_global,
            strict_global_with_project,
            auto_with_related,
        )

    (
        global_only,
        strict_global,
        strict_global_with_project,
        auto_with_related,
    ) = anyio.run(scenario)

    assert global_only.trace.search_call_count == 1
    assert strict_global.trace.search_call_count == 1
    assert strict_global_with_project.trace.search_call_count == 1
    assert auto_with_related.trace.search_call_count == 2
    assert len(temporal.requests) == 5
    assert [(req.project, req.include_scopes) for req in temporal.requests[-2:]] == [
        ("Heterarchy", (ContextScope.PROJECT, ContextScope.GLOBAL)),
        ("forge", (ContextScope.PROJECT,)),
    ]


def test_recall_stages_skip_intermediate_pack_rendering() -> None:
    """Intermediate search and temporal view stages must pass render_pack=False."""
    hit = _match("ctx-primary", project="alexandria", score=0.95, fts_score=0.95)
    search = _SearchFake(lambda _strategy, _project: [hit])
    temporal = _empty_temporal_fake()
    service = RecallService(
        cast(ContextTemporalSearchPort, search),
        temporal_recall_service=cast(MemoryTemporalRecallService, temporal),
        exact_selector_resolver=_ExactOne(hit),
    )

    async def scenario() -> tuple[RecallResult, RecallResult]:
        exact_res = await service.recall(
            RecallRequest(
                query="exact skip intermediate render",
                project="alexandria",
                selector=RecallExactSelector(note_id="ctx-primary"),
            )
        )
        search_res = await service.recall(
            RecallRequest(
                query="search skip intermediate render",
                project="alexandria",
                scope_mode=RecallScopeMode.STRICT,
                include_scopes=(ContextScope.PROJECT,),
            )
        )
        return exact_res, search_res

    exact_res, search_res = anyio.run(scenario)

    assert search.render_pack_calls == [False]
    assert temporal.view_render_packs == [False, False]
    assert [item.match.context.id for item in exact_res.matches] == ["ctx-primary"]
    assert [item.match.context.id for item in search_res.matches] == ["ctx-primary"]
