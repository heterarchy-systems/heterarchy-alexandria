"""Bounded agent-facing recall orchestration over existing retrieval authorities."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.recall.recall_historical import (
    HistoricalRecallCascade,
)
from app.memory.application.retrieval.recall.recall_policy import (
    FALLBACK_ROUTES,
    RecallMatchPolicy,
    RecallScopePolicy,
    lane_scope_keys,
    lane_scopes,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    recall_request_cache_scope,
)
from app.memory.application.retrieval.recall.recall_result import (
    build_recall_result,
    with_provenance,
)
from app.memory.application.retrieval.recall.recall_stages import (
    RecallStageExecutor,
    RecallStageOutput,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.domain.contracts.recall_contracts import (
    RecallExactSelectorResolver,
    RecallRequest,
)
from app.memory.domain.entities.recall import (
    RecallMatch,
    RecallResult,
    RecallStageTrace,
)
from app.memory.domain.event_enum.context_enums import ContextScope, RagStrategy
from app.memory.domain.event_enum.recall_enums import (
    RecallProjectAffinity,
    RecallRoute,
    RecallStageStatus,
)


class RecallService:
    """Resolve scopes and execute one observable, bounded recall cascade."""

    def __init__(
        self,
        context_service: ContextTemporalSearchPort,
        temporal_recall_service: MemoryTemporalRecallService,
        exact_selector_resolver: RecallExactSelectorResolver,
        session_rollback: Callable[[], Awaitable[None]],
    ) -> None:
        """Create a high-level recall service from existing authorities.

        Args:
            session_rollback: Required async rollback callback after failed SQL stages.
        """
        self._stage_executor = RecallStageExecutor(
            context_service=context_service,
            temporal_recall_service=temporal_recall_service,
            exact_selector_resolver=exact_selector_resolver,
            session_rollback=session_rollback,
        )
        self._historical_cascade = HistoricalRecallCascade(
            temporal_recall_service=temporal_recall_service,
            session_rollback=session_rollback,
        )

    async def recall(self, request: RecallRequest) -> RecallResult:
        """Recall current or historical memory through a bounded cascade.

        Raises:
            MemoryContextValidationError: When request or strict scope identity is
                invalid. Validation errors are never converted into degradation.
        """
        with recall_request_cache_scope():
            normalized = RecallScopePolicy.validated_request(request)
            scope_identity, recall_scopes, skipped_scopes = (
                RecallScopePolicy.resolve_scope_identity(normalized)
            )
            if normalized.as_of is not None and not normalized.exact_only:
                return await self._historical_cascade.recall(
                    request=normalized,
                    recall_scopes=recall_scopes,
                    skipped_scopes=skipped_scopes,
                )

            exact = await self._stage_executor.resolve_exact(
                request=normalized,
                scope_identity=scope_identity,
            )
            cascade = _CascadeState(
                traces=[exact.trace],
                warnings=[*skipped_scopes, *exact.trace.warnings],
                degraded_subsystems=["exact_source"] if exact.trace.degraded else [],
            )
            if exact.matches or normalized.exact_only:
                cascade.matches.extend(
                    with_provenance(
                        match,
                        route=RecallRoute.EXACT_SELECTOR,
                        affinity=(
                            RecallProjectAffinity.PRIMARY
                            if normalized.project is not None
                            else RecallProjectAffinity.GLOBAL
                        ),
                        exact_contribution=RecallScopePolicy.selector_kind(normalized),
                        temporal_eligible=exact.temporal_eligible,
                    )
                    for match in exact.matches
                )
                return cascade.result(normalized, recall_scopes, skipped_scopes)
            for route, project, affinity in _recall_lanes(normalized, recall_scopes):
                if RecallMatchPolicy.assess(cascade.matches).matched:
                    break
                scopes = lane_scopes(resolved=recall_scopes, affinity=affinity)
                if lane_scope_keys(project, scopes) <= cascade.covered:
                    cascade.skip(route, project)
                    continue
                cascade.record(
                    await self._stage_executor.run_stage(
                        route=route,
                        project=project,
                        scopes=scopes,
                        request=normalized,
                    ),
                    affinity=affinity,
                    scopes=scopes,
                )

            return cascade.result(normalized, recall_scopes, skipped_scopes)


@dataclass(slots=True, kw_only=True)
class _CascadeState:
    """Evidence accumulated across the lanes of one recall."""

    traces: list[RecallStageTrace]
    warnings: list[str]
    degraded_subsystems: list[str]
    matches: list[RecallMatch] = field(default_factory=list)
    covered: set[tuple[str | None, ContextScope]] = field(default_factory=set)
    effective_strategy: RagStrategy = RagStrategy.AUTO

    def result(
        self,
        request: RecallRequest,
        scopes: tuple[ContextScope, ...],
        skipped: tuple[str, ...],
    ) -> RecallResult:
        """Finalize exact and search results through the same evidence contract."""
        return build_recall_result(
            request,
            recall_scopes=scopes,
            stages=self.traces,
            raw_matches=self.matches,
            warnings=self.warnings,
            degraded_subsystems=self.degraded_subsystems,
            effective_strategy=self.effective_strategy,
            skipped_scopes=skipped,
            fallback_routes=tuple(
                stage.route
                for stage in self.traces
                if stage.status is RecallStageStatus.ATTEMPTED
                and stage.route in FALLBACK_ROUTES
            ),
        )

    def skip(self, route: RecallRoute, project: str | None) -> None:
        """Trace a lane whose scopes an earlier lane already searched."""
        self.traces.append(
            RecallStageTrace(
                route=route,
                status=RecallStageStatus.SKIPPED,
                hit_count=0,
                project=project,
                effective_strategy=None,
                reason="covered_by_prior_stage",
            )
        )

    def record(
        self,
        output: RecallStageOutput,
        affinity: RecallProjectAffinity,
        scopes: tuple[ContextScope, ...],
    ) -> None:
        """Merge one executed lane; a failed lane covers nothing."""
        trace = output.trace
        self.traces.append(trace)
        self.warnings.extend(trace.warnings)
        if trace.degraded:
            self.degraded_subsystems.append(trace.route.value)
        if trace.status is RecallStageStatus.ATTEMPTED:
            self.covered |= lane_scope_keys(trace.project, scopes)
        if trace.effective_strategy is not None:
            self.effective_strategy = trace.effective_strategy
        self.matches.extend(
            with_provenance(
                match,
                route=trace.route,
                affinity=affinity,
                exact_contribution=None,
                temporal_eligible=output.temporal_eligible,
            )
            for match in output.matches
        )


def _recall_lanes(
    request: RecallRequest,
    route_scopes: tuple[ContextScope, ...],
) -> list[tuple[RecallRoute, str | None, RecallProjectAffinity]]:
    """Order the primary, related-project and global lanes of a current recall."""
    lexical = request.strategy in (RagStrategy.TITLE_ONLY, RagStrategy.FTS_ONLY)
    lanes = [
        (
            RecallRoute.PRIMARY_FTS if lexical else RecallRoute.PRIMARY_SEMANTIC,
            request.project,
            RecallProjectAffinity.GLOBAL
            if route_scopes == (ContextScope.GLOBAL,)
            else RecallProjectAffinity.PRIMARY,
        )
    ]
    if ContextScope.PROJECT in route_scopes:
        lanes.extend(
            (
                RecallRoute.RELATED_PROJECT_FTS
                if lexical
                else RecallRoute.RELATED_PROJECT_SEMANTIC,
                project,
                RecallProjectAffinity.RELATED,
            )
            for project in request.related_projects
        )
    if ContextScope.GLOBAL in route_scopes:
        lanes.append(
            (
                RecallRoute.GLOBAL_FTS if lexical else RecallRoute.GLOBAL_SEMANTIC,
                None,
                RecallProjectAffinity.GLOBAL,
            )
        )
    return lanes
