"""Bounded agent-facing recall orchestration over existing retrieval authorities."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.recall.recall_historical import (
    HistoricalRecallCascade,
)
from app.memory.application.retrieval.recall.recall_policy import (
    RecallMatchPolicy,
    RecallScopePolicy,
    RecallStagePolicy,
    lane_scope_keys,
    strip_covered_global_scope,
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
    RecallScopeMode,
    RecallStageStatus,
)


class RecallService:
    """Resolve scopes and execute one observable, bounded recall cascade."""

    def __init__(
        self,
        context_service: ContextTemporalSearchPort,
        temporal_recall_service: MemoryTemporalRecallService,
        exact_selector_resolver: RecallExactSelectorResolver,
        session_rollback: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Create a high-level recall service from existing authorities.

        Args:
            context_service: Existing FTS/vector/hybrid Context search authority.
            temporal_recall_service: Existing temporal overlay authority.
            exact_selector_resolver: Canonical source-read adapter for exact selectors.
            session_rollback: Optional async rollback callback after failed SQL stages.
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

        Args:
            request: Typed high-level recall request.

        Returns:
            Recall result with matches, route trace, and bounded provenance.

        Raises:
            MemoryContextValidationError: When request or strict scope identity is
                invalid. Validation errors are never converted into degradation.
        """
        with recall_request_cache_scope():
            normalized = RecallScopePolicy.validated_request(request)
            scope_identity, recall_scopes, skipped_scopes = (
                RecallScopePolicy.resolve_scope_identity(normalized)
            )
            if normalized.as_of is not None:
                return await self._historical_cascade.recall(
                    request=normalized,
                    recall_scopes=recall_scopes,
                    skipped_scopes=skipped_scopes,
                )

            stage_traces = [
                RecallStageTrace(
                    route=RecallRoute.EXACT_SELECTOR,
                    status=RecallStageStatus.SKIPPED,
                    hit_count=0,
                    project=None,
                    effective_strategy=None,
                    reason=(
                        "selector_not_requested"
                        if normalized.selector is None
                        else "exact_selector_pending"
                    ),
                )
            ]
            warnings: list[str] = list(skipped_scopes)
            degraded_subsystems: list[str] = []
            if normalized.selector is not None:
                exact_output = await self._stage_executor.resolve_exact(
                    request=normalized,
                    scope_identity=scope_identity,
                )
                stage_traces[-1] = exact_output.trace
                if exact_output.trace.degraded:
                    degraded_subsystems.append("exact_source")
                    warnings.extend(exact_output.trace.warnings)
                if exact_output.matches:
                    return build_recall_result(
                        normalized,
                        scope_mode=normalized.scope_mode,
                        recall_scopes=recall_scopes,
                        stages=stage_traces,
                        raw_matches=[
                            with_provenance(
                                match,
                                route=RecallRoute.EXACT_SELECTOR,
                                affinity=(
                                    RecallProjectAffinity.PRIMARY
                                    if normalized.project is not None
                                    else RecallProjectAffinity.GLOBAL
                                ),
                                exact_contribution=RecallScopePolicy.selector_kind(
                                    normalized
                                ),
                                temporal_eligible=exact_output.temporal_eligible,
                            )
                            for match in exact_output.matches
                        ],
                        warnings=warnings,
                        degraded_subsystems=degraded_subsystems,
                        effective_strategy=RagStrategy.AUTO,
                        skipped_scopes=skipped_scopes,
                    )

            raw_matches: list[RecallMatch] = []
            effective_strategies: list[RagStrategy] = []
            executed_lanes: set[tuple[str | None, tuple[ContextScope, ...]]] = set()
            covered_scopes: set[ContextScope] = set()
            covered_scope_keys: set[tuple[str | None, ContextScope]] = set()
            primary_project = normalized.project
            primary_scopes = RecallScopePolicy.route_scopes(
                request=normalized,
                resolved_scopes=recall_scopes,
                project=primary_project,
            )
            primary_affinity = (
                RecallProjectAffinity.PRIMARY
                if ContextScope.PROJECT in primary_scopes
                else RecallProjectAffinity.GLOBAL
            )
            primary_semantic = await self._stage_executor.run_stage(
                route=RecallRoute.PRIMARY_SEMANTIC,
                query=normalized.query,
                project=primary_project,
                scopes=primary_scopes,
                request=normalized,
                strategy=RagStrategy.HYBRID,
            )
            if primary_semantic.trace.status is RecallStageStatus.ATTEMPTED:
                executed_lanes.add(
                    RecallScopePolicy.canonical_lane_key(
                        primary_project,
                        primary_scopes,
                    )
                )
                covered_scopes.update(primary_scopes)
                covered_scope_keys.update(
                    lane_scope_keys(primary_project, primary_scopes)
                )
            stage_traces.append(primary_semantic.trace)
            raw_matches.extend(
                with_provenance(
                    match,
                    route=RecallRoute.PRIMARY_SEMANTIC,
                    affinity=primary_affinity,
                    exact_contribution=None,
                    temporal_eligible=primary_semantic.temporal_eligible,
                )
                for match in primary_semantic.matches
            )
            RecallStagePolicy.record_stage_state(
                trace=primary_semantic.trace,
                warnings=warnings,
                degraded_subsystems=degraded_subsystems,
            )
            if primary_semantic.trace.effective_strategy is not None:
                effective_strategies.append(primary_semantic.trace.effective_strategy)

            related_projects = normalized.related_projects
            if (
                normalized.scope_mode is RecallScopeMode.STRICT
                and ContextScope.PROJECT not in recall_scopes
            ):
                related_projects = ()
            if not RecallMatchPolicy.has_confident(raw_matches):
                for project in related_projects:
                    related_scopes = strip_covered_global_scope(
                        RecallScopePolicy.route_scopes(
                            request=normalized,
                            resolved_scopes=recall_scopes,
                            project=project,
                        ),
                        covered_scopes,
                    )
                    related_lane = RecallScopePolicy.canonical_lane_key(
                        project,
                        related_scopes,
                    )
                    related_scope_keys = lane_scope_keys(project, related_scopes)
                    if (
                        not related_scopes
                        or related_lane in executed_lanes
                        or related_scope_keys <= covered_scope_keys
                    ):
                        stage_traces.append(
                            RecallStageTrace(
                                route=RecallRoute.RELATED_PROJECT_SEMANTIC,
                                status=RecallStageStatus.SKIPPED,
                                hit_count=0,
                                project=project,
                                effective_strategy=None,
                                reason="covered_by_prior_stage",
                            )
                        )
                        continue
                    related_semantic = await self._stage_executor.run_stage(
                        route=RecallRoute.RELATED_PROJECT_SEMANTIC,
                        query=normalized.query,
                        project=project,
                        scopes=related_scopes,
                        request=normalized,
                        strategy=RagStrategy.HYBRID,
                    )
                    if related_semantic.trace.status is RecallStageStatus.ATTEMPTED:
                        executed_lanes.add(related_lane)
                        covered_scopes.update(related_scopes)
                        covered_scope_keys.update(related_scope_keys)
                    stage_traces.append(related_semantic.trace)
                    raw_matches.extend(
                        with_provenance(
                            match,
                            route=RecallRoute.RELATED_PROJECT_SEMANTIC,
                            affinity=RecallProjectAffinity.RELATED,
                            exact_contribution=None,
                            temporal_eligible=related_semantic.temporal_eligible,
                        )
                        for match in related_semantic.matches
                    )
                    RecallStagePolicy.record_stage_state(
                        trace=related_semantic.trace,
                        warnings=warnings,
                        degraded_subsystems=degraded_subsystems,
                    )
                    if related_semantic.trace.effective_strategy is not None:
                        effective_strategies.append(
                            related_semantic.trace.effective_strategy
                        )
                    if RecallMatchPolicy.has_confident(raw_matches):
                        break

            if not RecallMatchPolicy.has_confident(raw_matches) and (
                normalized.scope_mode is RecallScopeMode.AUTO
                or ContextScope.GLOBAL in recall_scopes
            ):
                global_scopes = (ContextScope.GLOBAL,)
                global_lane = RecallScopePolicy.canonical_lane_key(None, global_scopes)
                if (
                    ContextScope.GLOBAL in covered_scopes
                    or global_lane in executed_lanes
                ):
                    stage_traces.append(
                        RecallStageTrace(
                            route=RecallRoute.GLOBAL_SEMANTIC,
                            status=RecallStageStatus.SKIPPED,
                            hit_count=0,
                            project=None,
                            effective_strategy=None,
                            reason="covered_by_prior_stage",
                        )
                    )
                else:
                    global_semantic = await self._stage_executor.run_stage(
                        route=RecallRoute.GLOBAL_SEMANTIC,
                        query=normalized.query,
                        project=None,
                        scopes=global_scopes,
                        request=normalized,
                        strategy=RagStrategy.HYBRID,
                    )
                    stage_traces.append(global_semantic.trace)
                    raw_matches.extend(
                        with_provenance(
                            match,
                            route=RecallRoute.GLOBAL_SEMANTIC,
                            affinity=RecallProjectAffinity.GLOBAL,
                            exact_contribution=None,
                            temporal_eligible=global_semantic.temporal_eligible,
                        )
                        for match in global_semantic.matches
                    )
                    RecallStagePolicy.record_stage_state(
                        trace=global_semantic.trace,
                        warnings=warnings,
                        degraded_subsystems=degraded_subsystems,
                    )
                    if global_semantic.trace.effective_strategy is not None:
                        effective_strategies.append(
                            global_semantic.trace.effective_strategy
                        )

            fallback_routes = tuple(
                stage.route
                for stage in stage_traces
                if stage.status is RecallStageStatus.ATTEMPTED
                and stage.route
                in {
                    RecallRoute.RELATED_PROJECT_FTS,
                    RecallRoute.RELATED_PROJECT_SEMANTIC,
                    RecallRoute.GLOBAL_FTS,
                    RecallRoute.GLOBAL_SEMANTIC,
                }
            )
            return build_recall_result(
                normalized,
                scope_mode=normalized.scope_mode,
                recall_scopes=recall_scopes,
                stages=stage_traces,
                raw_matches=raw_matches,
                warnings=warnings,
                degraded_subsystems=degraded_subsystems,
                effective_strategy=(
                    effective_strategies[-1]
                    if effective_strategies
                    else RagStrategy.AUTO
                ),
                skipped_scopes=skipped_scopes,
                fallback_routes=fallback_routes,
            )
