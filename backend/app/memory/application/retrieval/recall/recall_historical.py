"""Historical recall cascade over the existing temporal authority."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from app.memory.application.retrieval.recall.recall_policy import (
    RecallMatchPolicy,
    RecallScopePolicy,
    RecallStagePolicy,
    lane_scope_keys,
    lane_scopes,
)
from app.memory.application.retrieval.recall.recall_result import (
    build_recall_result,
    with_provenance,
)
from app.memory.application.retrieval.session_recovery import safe_session_rollback
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.domain.contracts.recall_contracts import RecallRequest
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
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
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError


class HistoricalRecallCascade:
    """Use the temporal recall service for each bounded historical lane."""

    def __init__(
        self,
        temporal_recall_service: MemoryTemporalRecallService,
        session_rollback: Callable[[], Awaitable[None]],
    ) -> None:
        """Initialize the existing temporal recall authority.

        Args:
            session_rollback: Optional async rollback callback after failed SQL stages.
        """
        self._temporal_recall_service = temporal_recall_service
        self._session_rollback = session_rollback

    async def recall(
        self,
        request: RecallRequest,
        recall_scopes: tuple[ContextScope, ...],
        skipped_scopes: tuple[str, ...],
    ) -> RecallResult:
        """Use the existing temporal service for every historical stage.

        Raises:
            MemoryContextValidationError: If temporal recall validation fails.
            asyncio.CancelledError: If the async operation is cancelled.
        """
        stage_traces = [
            RecallStageTrace(
                route=RecallRoute.EXACT_SELECTOR,
                status=RecallStageStatus.SKIPPED,
                hit_count=0,
                project=None,
                effective_strategy=None,
                reason="historical_recall_uses_temporal_authority",
            )
        ]
        raw_matches: list[RecallMatch] = []
        warnings: list[str] = list(skipped_scopes)
        degraded_subsystems: list[str] = []
        lanes: list[tuple[str | None, RecallProjectAffinity]] = [
            (request.project, RecallProjectAffinity.PRIMARY)
        ]
        if ContextScope.PROJECT in recall_scopes:
            lanes.extend(
                (project, RecallProjectAffinity.RELATED)
                for project in request.related_projects
            )
        if ContextScope.GLOBAL in recall_scopes:
            lanes.append((None, RecallProjectAffinity.GLOBAL))
        covered: set[tuple[str | None, ContextScope]] = set()
        effective_strategy = RagStrategy.AUTO
        for project, affinity in lanes:
            scopes = lane_scopes(resolved=recall_scopes, affinity=affinity)
            scope_keys = lane_scope_keys(project, scopes)
            if scope_keys <= covered:
                continue
            try:
                pack = await self._temporal_recall_service.recall(
                    MemoryTemporalRecallRequest(
                        query=request.query,
                        mode=MemoryTemporalRecallMode.HISTORICAL,
                        as_of=request.as_of,
                        known_at=request.known_at,
                        report_period=request.report_period,
                        entity=request.entity,
                        strategy=request.strategy,
                        limit=max(request.limit, 2),
                        project=project,
                        kind=request.kind,
                        include_scopes=scopes,
                        workspace_id=request.workspace_id,
                        agent_id=request.agent_id,
                        user_id=request.user_id,
                        session_id=request.session_id,
                        include_lifecycle_statuses=RecallScopePolicy.historical_lifecycle_statuses(
                            request
                        ),
                    )
                )
            except MemoryContextValidationError:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await safe_session_rollback(self._session_rollback)
                stage_traces.append(
                    RecallStageTrace(
                        route=RecallRoute.TEMPORAL_HISTORICAL,
                        status=RecallStageStatus.FAILED,
                        hit_count=0,
                        project=project,
                        effective_strategy=None,
                        reason="temporal_stage_failed",
                        warnings=(
                            f"Historical temporal lane unavailable "
                            f"[{RecallStagePolicy.exception_name(exc)}].",
                        ),
                        degraded=True,
                    )
                )
                degraded_subsystems.append("temporal_recall")
                continue
            covered |= scope_keys
            effective_strategy = pack.effective_strategy
            warnings.extend(pack.warnings)
            stage_traces.append(
                RecallStageTrace(
                    route=RecallRoute.TEMPORAL_HISTORICAL,
                    status=RecallStageStatus.ATTEMPTED,
                    hit_count=len(pack.matches),
                    project=project,
                    effective_strategy=pack.effective_strategy,
                    reason=("matches" if pack.matches else "no_matches"),
                    warnings=tuple(pack.warnings),
                    degraded=False,
                )
            )
            raw_matches.extend(
                with_provenance(
                    item.match,
                    route=RecallRoute.TEMPORAL_HISTORICAL,
                    affinity=affinity,
                    exact_contribution=None,
                    temporal_eligible=True,
                )
                for item in pack.matches
            )
            if RecallMatchPolicy.assess(raw_matches).matched:
                break

        return build_recall_result(
            request,
            recall_scopes=recall_scopes,
            stages=stage_traces,
            skipped_scopes=skipped_scopes,
            raw_matches=raw_matches,
            warnings=warnings,
            degraded_subsystems=degraded_subsystems,
            effective_strategy=effective_strategy,
            fallback_routes=tuple(
                stage.route
                for stage in stage_traces
                if stage.route is RecallRoute.TEMPORAL_HISTORICAL
                and stage.status is RecallStageStatus.ATTEMPTED
            ),
        )
