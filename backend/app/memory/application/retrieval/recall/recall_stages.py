"""Existing exact and search I/O authorities used by recall cascades."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.planning.context_scope_filter import (
    context_matches_scope,
)
from app.memory.application.retrieval.recall.recall_policy import (
    RecallScopePolicy,
    RecallStagePolicy,
)
from app.memory.application.retrieval.session_recovery import safe_session_rollback
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
    temporal_candidate_limit,
)
from app.memory.domain.contracts.context_recall_contracts import ScopeIdentity
from app.memory.domain.contracts.recall_contracts import (
    RecallExactSelectorResolver,
    RecallRequest,
)
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.entities.context_read_models import (
    ContextPack,
    ContextSearchMatch,
)
from app.memory.domain.entities.recall import RecallStageTrace
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.recall_enums import RecallRoute, RecallStageStatus
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError


@dataclass(frozen=True, slots=True, kw_only=True)
class RecallStageOutput:
    """Internal output from one bounded retrieval stage."""

    matches: tuple[ContextSearchMatch, ...]
    trace: RecallStageTrace
    temporal_eligible: bool | None


class RecallStageExecutor:
    """Run exact selectors and existing Context retrieval lanes."""

    def __init__(
        self,
        context_service: ContextTemporalSearchPort,
        temporal_recall_service: MemoryTemporalRecallService,
        exact_selector_resolver: RecallExactSelectorResolver,
        session_rollback: Callable[[], Awaitable[None]],
    ) -> None:
        """Initialize the existing retrieval and temporal authorities.

        Args:
            session_rollback: Optional async rollback callback after failed SQL stages.
        """
        self._context_service = context_service
        self._temporal_recall_service = temporal_recall_service
        self._exact_selector_resolver = exact_selector_resolver
        self._session_rollback = session_rollback

    async def resolve_exact(
        self,
        request: RecallRequest,
        scope_identity: ScopeIdentity,
    ) -> RecallStageOutput:
        """Resolve one exact selector through the optional canonical source port.

        Raises:
            MemoryContextValidationError: If exact selector or temporal validation fails.
            asyncio.CancelledError: If the async operation is cancelled.
        """
        if request.selector is None:
            return RecallStageOutput(
                matches=(),
                trace=RecallStageTrace(
                    route=RecallRoute.EXACT_SELECTOR,
                    status=RecallStageStatus.SKIPPED,
                    hit_count=0,
                    project=None,
                    effective_strategy=None,
                    reason="selector_not_requested",
                ),
                temporal_eligible=None,
            )
        try:
            matches = await self._exact_selector_resolver.resolve(
                request.selector, known_at=request.known_at
            )
        except MemoryContextValidationError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await safe_session_rollback(self._session_rollback)
            return RecallStageOutput(
                matches=(),
                trace=RecallStageTrace(
                    route=RecallRoute.EXACT_SELECTOR,
                    status=RecallStageStatus.FAILED,
                    hit_count=0,
                    project=request.project,
                    effective_strategy=None,
                    reason="exact_selector_failed",
                    warnings=(
                        "Exact selector unavailable "
                        f"[{RecallStagePolicy.exception_name(exc)}].",
                    ),
                    degraded=True,
                ),
                temporal_eligible=None,
            )
        statuses = request.include_lifecycle_statuses
        if not statuses and request.as_of is not None:
            statuses = RecallScopePolicy.historical_lifecycle_statuses(request)
        allowed = ContextRecallLifecycleStatus.obsidian_values(statuses)
        filtered = [
            match
            for match in matches
            if context_matches_scope(context=match.context, scope_filter=scope_identity)
            and (request.kind is None or match.context.kind is request.kind)
            and (
                request.entity is None
                or request.entity == match.context.context_metadata.get("entity")
            )
            and (
                request.report_period is None
                or request.report_period
                == match.context.context_metadata.get(
                    "week" if "-W" in request.report_period else "date"
                )
            )
            and (
                match.context.context_metadata.get("source_status")
                or match.context.context_metadata.get("lifecycle_status", "active")
            ).lower()
            in allowed
        ]
        if not filtered:
            return RecallStageOutput(
                matches=(),
                trace=RecallStageTrace(
                    route=RecallRoute.EXACT_SELECTOR,
                    status=RecallStageStatus.ATTEMPTED,
                    hit_count=0,
                    project=request.project,
                    effective_strategy=None,
                    reason="exact_selector_not_found",
                ),
                temporal_eligible=None,
            )
        source_pack = ContextPack(
            query=request.query,
            strategy=RagStrategy.AUTO,
            effective_strategy=RagStrategy.AUTO,
            warnings=(),
            recall_scopes=scope_identity.include_scopes,
            matches=tuple(filtered),
        )
        try:
            temporal_view = await self._temporal_recall_service.apply_view(
                source_pack,
                MemoryTemporalRecallRequest(
                    query=request.query,
                    mode=(
                        MemoryTemporalRecallMode.CURRENT
                        if request.as_of is None
                        else MemoryTemporalRecallMode.HISTORICAL
                    ),
                    strategy=RagStrategy.AUTO,
                    limit=request.limit,
                    project=request.project,
                    kind=request.kind,
                    include_scopes=scope_identity.include_scopes,
                    workspace_id=request.workspace_id,
                    agent_id=request.agent_id,
                    user_id=request.user_id,
                    session_id=request.session_id,
                    include_lifecycle_statuses=request.include_lifecycle_statuses,
                    as_of=request.as_of,
                    known_at=request.known_at,
                ),
            )
        except MemoryContextValidationError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await safe_session_rollback(self._session_rollback)
            if request.exact_only:
                return RecallStageOutput(
                    matches=(),
                    trace=RecallStageTrace(
                        route=RecallRoute.EXACT_SELECTOR,
                        status=RecallStageStatus.FAILED,
                        hit_count=0,
                        project=request.project,
                        effective_strategy=None,
                        reason="exact_temporal_check_failed",
                        warnings=("Exact source eligibility could not be verified.",),
                        degraded=True,
                    ),
                    temporal_eligible=None,
                )
            return RecallStageOutput(
                matches=tuple(filtered),
                trace=RecallStageTrace(
                    route=RecallRoute.EXACT_SELECTOR,
                    status=RecallStageStatus.ATTEMPTED,
                    hit_count=len(filtered),
                    project=request.project,
                    effective_strategy=None,
                    reason="exact_match_temporal_projection_unavailable",
                    warnings=(
                        "Exact canonical source read preserved; temporal projection "
                        f"unavailable [{RecallStagePolicy.exception_name(exc)}].",
                    ),
                    degraded=True,
                ),
                temporal_eligible=None,
            )
        viewed_matches = tuple(item.match for item in temporal_view.matches)
        return RecallStageOutput(
            matches=viewed_matches,
            trace=RecallStageTrace(
                route=RecallRoute.EXACT_SELECTOR,
                status=RecallStageStatus.ATTEMPTED,
                hit_count=len(viewed_matches),
                project=request.project,
                effective_strategy=None,
                reason=(
                    "exact_match"
                    if viewed_matches
                    else "exact_version_unavailable"
                    if request.known_at is not None
                    else "exact_selector_not_current"
                ),
                warnings=tuple(temporal_view.warnings),
            ),
            temporal_eligible=bool(viewed_matches),
        )

    async def run_stage(
        self,
        route: RecallRoute,
        project: str | None,
        scopes: tuple[ContextScope, ...],
        request: RecallRequest,
    ) -> RecallStageOutput:
        """Run an existing Context search lane and classify degradation.

        Raises:
            MemoryContextValidationError: If search or temporal validation fails.
            asyncio.CancelledError: If the async operation is cancelled.
        """
        try:
            candidate_limit = max(request.limit, 2)
            pack = await self._context_service.search(
                query=request.query,
                strategy=request.strategy,
                limit=(
                    temporal_candidate_limit(request.limit)
                    if request.strategy is RagStrategy.VECTOR_ONLY
                    else candidate_limit
                ),
                project=project,
                kind=request.kind,
                include_scopes=list(scopes),
                workspace_id=request.workspace_id,
                agent_id=request.agent_id,
                user_id=request.user_id,
                session_id=request.session_id,
                include_lifecycle_statuses=list(request.include_lifecycle_statuses)
                or None,
                prefer_memory_functions=None,
                created_after=None,
                created_before=None,
                report_period=request.report_period,
                entity=request.entity,
                include_vector_candidates=request.strategy is RagStrategy.VECTOR_ONLY,
            )
            temporal_view = await self._temporal_recall_service.apply_view(
                pack,
                MemoryTemporalRecallRequest(
                    query=request.query,
                    mode=MemoryTemporalRecallMode.CURRENT,
                    strategy=request.strategy,
                    limit=candidate_limit,
                    project=project,
                    kind=request.kind,
                    include_scopes=scopes,
                    workspace_id=request.workspace_id,
                    agent_id=request.agent_id,
                    user_id=request.user_id,
                    session_id=request.session_id,
                    include_lifecycle_statuses=request.include_lifecycle_statuses,
                    as_of=request.as_of,
                    known_at=request.known_at,
                ),
            )
        except MemoryContextValidationError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await safe_session_rollback(self._session_rollback)
            return RecallStageOutput(
                matches=(),
                trace=RecallStageTrace(
                    route=route,
                    status=RecallStageStatus.FAILED,
                    hit_count=0,
                    project=project,
                    effective_strategy=None,
                    reason="retrieval_stage_failed",
                    warnings=(
                        f"{route.value} unavailable [{RecallStagePolicy.exception_name(exc)}]; "
                        "bounded fallback continued.",
                    ),
                    degraded=True,
                ),
                temporal_eligible=None,
            )
        degraded = RecallStagePolicy.pack_is_degraded(
            warnings=temporal_view.warnings,
            effective_strategy=pack.effective_strategy,
            requested_strategy=request.strategy,
        )
        return RecallStageOutput(
            matches=tuple(item.match for item in temporal_view.matches),
            trace=RecallStageTrace(
                route=route,
                status=RecallStageStatus.ATTEMPTED,
                hit_count=len(temporal_view.matches),
                project=project,
                effective_strategy=pack.effective_strategy,
                reason=("matches" if temporal_view.matches else "no_matches"),
                warnings=tuple(temporal_view.warnings),
                degraded=degraded,
            ),
            temporal_eligible=True,
        )
