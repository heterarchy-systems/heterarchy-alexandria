"""In-process backend orchestration for Memory Steward readiness and refresh."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from sqlalchemy.exc import SQLAlchemyError

from app.memory.application.contexts.records.context_service_ports import (
    ContextReadinessPort,
)
from app.memory.application.memory_compacts.lifecycle.current_compact_gates import (
    current_compact_freshness_warnings,
    require_rag_healthy_for_current,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.application.memory_compacts.review.memory_compact_review_contracts import (
    MemoryCompactReviewResult,
)
from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryCompactRefreshStatus,
    MemoryCompactReviewVerdict,
    MemoryCompactStatus,
    MemoryStewardReadinessWarningCode as _WarnCode,
)
from app.memory.domain.repositories.memory_compacts.memory_compact_repository_contracts import (
    MemoryCompactCreate,
    MemoryCompactSourceRefCreate,
)
from app.memory.interface.schemas.memory_compact.memory_compact_schema import (
    MemoryCompactRagGateResponse,
    MemoryCompactResponse,
)
from app.operations.application.steward.memory_steward_compact_refresh import (
    refresh_compact_payload,
    utc_now_text,
)
from app.operations.application.steward.memory_steward_readiness_policy import (
    needs_current_compact_refresh,
    rag_health_blocking_warnings,
    readiness_next_actions,
    readiness_warnings,
    review_blocking_warnings,
)
from app.operations.interface.schemas.operations.steward.memory_steward_compact_schema import (
    CompactSourceRefPayload,
    CurrentCompactPayload,
    CurrentCompactReviewPayload,
    CurrentCompactReviewScorePayload,
    CurrentCompactSourceRefPayload,
    RagStatusPayload,
    ReadinessSummaryPayload,
    ReadinessToolOutputPayload,
    RefreshCurrentCompactOutputPayload,
)
from app.shared.exceptions.memory_compact_exceptions import (
    MemoryCompactNotFoundError,
    MemoryCompactValidationError,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextDomainError


class MemoryStewardCompactService:
    """Compose RAG health, CURRENT compact review, and refresh in-process."""

    def __init__(
        self,
        context_readiness: ContextReadinessPort,
        compact_service: MemoryCompactService,
    ) -> None:
        """Initialize steward compact dependencies.

        Args:
            context_readiness: RAG health readiness reader.
            compact_service: Memory Compact lifecycle and review facade.
        """
        self._context_readiness = context_readiness
        self._compact_service = compact_service

    async def readiness(
        self,
        project: str | None = None,
        max_compact_age_days: int = 30,
    ) -> ReadinessToolOutputPayload:
        """Return one Memory Steward readiness summary in a single backend call.

        Args:
            project: Optional project filter for the current compact.
            max_compact_age_days: Maximum acceptable age for the current compact.

        Returns:
            Composed readiness output payload.
        """
        bounded_max_age_days = max(max_compact_age_days, 1)
        try:
            health = await self._context_readiness.rag_health_with_index_status()
        except (
            SQLAlchemyError,
            MemoryContextDomainError,
            OSError,
            RuntimeError,
        ) as exc:
            return _rag_status_unavailable_readiness(
                project=project,
                max_compact_age_days=bounded_max_age_days,
                error_message=str(exc),
            )
        rag = RagStatusPayload(
            fts=health.fts.value,
            vector=health.vector.value,
            embedding=health.embedding.value,
            warnings=tuple(health.warnings),
        )
        compact_payload = CurrentCompactPayload(
            project=project,
            max_age_days=bounded_max_age_days,
        )
        compact_review: CurrentCompactReviewPayload | None = None
        try:
            current_entity = await self._compact_service.current(project=project)
            compact_payload = _current_compact_payload(
                current_entity,
                warnings=current_compact_freshness_warnings(
                    current_entity, bounded_max_age_days
                ),
            )
            review_entity = await self._compact_service.review(current_entity.id)
            compact_review = _compact_review_payload(review_entity)
        except MemoryCompactNotFoundError:
            pass

        compact_age_days = compact_payload.calculated_age_days()
        warnings = readiness_warnings(
            rag=rag,
            compact=compact_payload,
            compact_age_days=compact_age_days,
            max_compact_age_days=bounded_max_age_days,
        )
        warnings.extend(_compact_review_warnings(compact_review))
        next_actions = readiness_next_actions(warnings=warnings)
        return ReadinessToolOutputPayload(
            ready=not warnings,
            status="ready" if not warnings else "needs_attention",
            project=project,
            rag=rag,
            current_memory_compact=compact_payload.model_copy(
                update={
                    "age_days": compact_age_days,
                    "max_age_days": bounded_max_age_days,
                }
            ),
            current_memory_compact_review=compact_review,
            warnings=tuple(warnings),
            next_actions=tuple(next_actions),
        )

    async def refresh_current_compact(
        self,
        *,
        project: str | None = None,
        max_compact_age_days: int = 30,
        apply: bool = False,
        force: bool = False,
        covered_to: str | None = None,
        draft_only: bool = False,
        source_refs: Sequence[CompactSourceRefPayload] | None = None,
        semantic_template: Mapping[str, str] | str | None = None,
        final_markdown: str | None = None,
    ) -> RefreshCurrentCompactOutputPayload:
        """Plan or apply a CURRENT Memory Compact refresh in-process.

        Args:
            project: Optional project filter for the compact.
            max_compact_age_days: Maximum acceptable age for the current compact.
            apply: Create the compact when refresh is required or forced.
            force: Create a compact even when readiness is already fresh.
            covered_to: Optional deterministic coverage end timestamp.
            draft_only: Create a DRAFT for semantic editing instead of CURRENT.
            source_refs: Optional project-specific source references.
            semantic_template: Optional project-specific section content.
            final_markdown: Optional final agent-edited Markdown body.

        Returns:
            Refresh plan, optional creation result, and post-refresh readiness.
        """
        initial_readiness = await self.readiness(
            project=project,
            max_compact_age_days=max_compact_age_days,
        )
        summary = ReadinessSummaryPayload(
            ready=initial_readiness.ready,
            status=initial_readiness.status,
            project=initial_readiness.project,
            rag=initial_readiness.rag,
            current_memory_compact=initial_readiness.current_memory_compact,
            current_memory_compact_review=initial_readiness.current_memory_compact_review,
            warnings=initial_readiness.warnings,
            next_actions=initial_readiness.next_actions,
        )
        refresh_required = force or needs_current_compact_refresh(
            initial_readiness.warnings
        )
        rag_blocked_reasons = rag_health_blocking_warnings(initial_readiness.warnings)
        review_blocked_reasons = (
            () if draft_only else review_blocking_warnings(initial_readiness.warnings)
        )
        blocked_reasons = rag_blocked_reasons + review_blocked_reasons
        blocked_next_actions = tuple(
            action
            for action in initial_readiness.next_actions
            if action.code == "repair_rag_index"
        )
        refresh_status = (
            MemoryCompactRefreshStatus.REFRESH_REQUIRED.value
            if refresh_required
            else MemoryCompactRefreshStatus.UP_TO_DATE.value
        )
        if refresh_required and rag_blocked_reasons:
            refresh_status = MemoryCompactRefreshStatus.BLOCKED_BY_RAG_HEALTH.value
        elif refresh_required and review_blocked_reasons:
            refresh_status = MemoryCompactRefreshStatus.BLOCKED_BY_COMPACT_REVIEW.value

        compact_draft = refresh_compact_payload(
            project=project,
            readiness=summary,
            covered_to=covered_to or utc_now_text(),
            source_refs=source_refs,
            semantic_template=semantic_template,
            final_markdown=final_markdown,
        )
        if draft_only:
            compact_draft = compact_draft.model_copy(
                update={"status": MemoryCompactStatus.DRAFT.value}
            )
        created = None
        post_refresh_readiness = initial_readiness
        if apply and refresh_required and not blocked_reasons:
            target_status = (
                MemoryCompactStatus.DRAFT if draft_only else MemoryCompactStatus.CURRENT
            )
            rag_gate_response = None
            if target_status is MemoryCompactStatus.CURRENT:
                gate_pass = await require_rag_healthy_for_current(
                    self._context_readiness
                )
                rag_gate_response = MemoryCompactRagGateResponse(
                    gate_status="passed",
                    checked_at=gate_pass.checked_at,
                    fingerprint=gate_pass.fingerprint,
                    warnings=list(gate_pass.warnings),
                )
            compact = await self._compact_service.create(
                MemoryCompactCreate(
                    project=project,
                    covered_from=_parse_iso_timestamp(compact_draft.covered_from),
                    covered_to=_parse_iso_timestamp(compact_draft.covered_to),
                    markdown_body=compact_draft.markdown_body,
                    status=target_status,
                    source_refs=tuple(
                        MemoryCompactSourceRefCreate(
                            source_type=ref.source_type,
                            source_id=ref.source_id,
                            title=ref.title,
                            detail_path=ref.detail_path,
                            source_hash=ref.source_hash,
                        )
                        for ref in compact_draft.source_refs
                    ),
                )
            )
            created = MemoryCompactResponse.from_entity(
                compact, rag_gate=rag_gate_response
            ).model_dump(mode="json")
            if draft_only:
                refresh_status = MemoryCompactRefreshStatus.DRAFT_CREATED.value
            else:
                post_refresh_readiness = await self.readiness(
                    project=project,
                    max_compact_age_days=max_compact_age_days,
                )
                refresh_status = MemoryCompactRefreshStatus.REFRESHED.value

        return RefreshCurrentCompactOutputPayload(
            status=refresh_status,
            apply=apply,
            force=force,
            refresh_required=refresh_required,
            blocked_reasons=blocked_reasons,
            blocked_next_actions=blocked_next_actions,
            readiness=initial_readiness,
            compact_draft=compact_draft,
            created=created,
            post_refresh_readiness=post_refresh_readiness,
        )


def _parse_iso_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MemoryCompactValidationError(
            f"Invalid ISO-8601 timestamp: {value}"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _rag_status_unavailable_readiness(
    project: str | None,
    max_compact_age_days: int,
    error_message: str,
) -> ReadinessToolOutputPayload:
    warnings = [_WarnCode.RAG_STATUS_UNAVAILABLE.value]
    next_actions = readiness_next_actions(warnings=warnings)
    return ReadinessToolOutputPayload(
        ready=False,
        status="needs_attention",
        project=project,
        rag=RagStatusPayload(warnings=(error_message,)),
        current_memory_compact=CurrentCompactPayload(
            project=project,
            max_age_days=max_compact_age_days,
        ),
        current_memory_compact_review=None,
        warnings=tuple(warnings),
        next_actions=tuple(next_actions),
    )


def _current_compact_payload(
    compact: MemoryCompact,
    *,
    warnings: Sequence[str],
) -> CurrentCompactPayload:
    return CurrentCompactPayload(
        id=compact.id,
        project=compact.project,
        status=compact.status.value,
        updated_at=compact.updated_at.astimezone(UTC)
        .isoformat()
        .replace("+00:00", "Z"),
        warnings=tuple(warnings),
        source_refs=tuple(
            CurrentCompactSourceRefPayload(
                source_id=ref.source_id,
                detail_path=ref.detail_path,
                source_hash=ref.source_hash,
            )
            for ref in compact.source_refs
        ),
    )


def _compact_review_payload(
    review: MemoryCompactReviewResult,
) -> CurrentCompactReviewPayload:
    return CurrentCompactReviewPayload(
        compact_id=review.compact_id,
        verdict=review.verdict.value,
        total_score=review.total_score,
        max_score=review.max_score,
        scores=tuple(
            CurrentCompactReviewScorePayload(
                code=item.code,
                label=item.label,
                score=item.score,
                required=item.required,
                reasons=tuple(item.reasons),
            )
            for item in review.scores
        ),
        missing_refs=tuple(review.missing_refs),
        contradictions=tuple(review.contradictions),
        stale_reasons=tuple(review.stale_reasons),
        recommended_actions=tuple(review.recommended_actions),
    )


def _compact_review_warnings(
    compact_review: CurrentCompactReviewPayload | None,
) -> list[str]:
    if compact_review is None:
        return []
    if compact_review.verdict == MemoryCompactReviewVerdict.BLOCKED:
        return [_WarnCode.CURRENT_MEMORY_COMPACT_REVIEW_BLOCKED.value]
    if compact_review.verdict == MemoryCompactReviewVerdict.NEEDS_REVISION:
        return [_WarnCode.CURRENT_MEMORY_COMPACT_REVIEW_NEEDS_REVISION.value]
    return []
