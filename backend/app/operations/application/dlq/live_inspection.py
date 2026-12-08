"""Read live DLQ evidence and classify retry eligibility without mutation."""

from __future__ import annotations

from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterContext,
    MaintenanceDeadLetterInspection,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterOutcomeClass,
    MaintenanceDeadLetterRecommendedAction,
    MaintenanceJobStatus,
)


class LiveInspection:
    """Classify retained live queue evidence without mutating Redis state."""

    def inspect(
        self, context: MaintenanceDeadLetterContext
    ) -> MaintenanceDeadLetterInspection:
        """Classify retained live evidence before choosing a DLQ action.

        Args:
            context: Dead-letter entry with original job and source evidence.

        Returns:
            Bounded inspection with a canonical recommendation.
        """
        entry = context.entry
        job = context.original_job
        source_request = context.source_request
        source_identity = _source_identity(request=source_request, job=job)
        identities: tuple[str, ...] = (
            (source_identity,) if source_request is not None else ()
        )
        if job is None:
            return _inspection(
                context=context,
                identities=identities,
                source_identity=source_identity,
                outcome_class=MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.RECONCILE_MISSING_JOB,
            )
        if entry.lifecycle.startswith("RETRIED:"):
            return _inspection(
                context=context,
                identities=identities,
                source_identity=source_identity,
                outcome_class=(
                    MaintenanceDeadLetterOutcomeClass.OBSOLETE
                    if job.status is MaintenanceJobStatus.SUCCEEDED
                    else MaintenanceDeadLetterOutcomeClass.NON_RETRYABLE
                ),
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.OBSERVE_ORIGINAL_JOB,
            )
        if job.status is MaintenanceJobStatus.SUCCEEDED:
            return _inspection(
                context=context,
                identities=identities,
                source_identity=source_identity,
                outcome_class=MaintenanceDeadLetterOutcomeClass.OBSOLETE,
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.RETIRE_OBSOLETE_ENTRY,
            )
        if job.status is not MaintenanceJobStatus.FAILED:
            return _inspection(
                context=context,
                identities=identities,
                source_identity=source_identity,
                outcome_class=MaintenanceDeadLetterOutcomeClass.NON_RETRYABLE,
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.OBSERVE_ACTIVE_JOB,
            )
        if source_request is None:
            return _inspection(
                context=context,
                identities=identities,
                source_identity=source_identity,
                outcome_class=MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.RETAIN_AND_RECONCILE_SOURCE,
            )
        return _inspection(
            context=context,
            identities=identities,
            source_identity=source_identity,
            outcome_class=MaintenanceDeadLetterOutcomeClass.DEFINITIVE_FAILURE,
            retryable=True,
            recommended_action=MaintenanceDeadLetterRecommendedAction.RETRY_SAME_IDENTITY,
        )


def _inspection(
    context: MaintenanceDeadLetterContext,
    *,
    identities: tuple[str, ...],
    source_identity: str,
    outcome_class: MaintenanceDeadLetterOutcomeClass,
    retryable: bool,
    recommended_action: MaintenanceDeadLetterRecommendedAction,
) -> MaintenanceDeadLetterInspection:
    """Assemble one immutable live-evidence inspection.

    Args:
        context: Retained DLQ entry and original job/source evidence.
        identities: Stable job source identities when retained.
        source_identity: Existing source-evidence classification.
        outcome_class: Evidence classification for the observed state.
        retryable: Whether evidence permits same-ID retry.
        recommended_action: Canonical next action for the observed state.

    Returns:
        Typed inspection with bounded error history.
    """
    entry = context.entry
    errors = tuple(
        item.error_summary for item in entry.attempt_history if item.error_summary
    )
    if entry.error_summary and entry.error_summary not in errors:
        errors += (entry.error_summary,)
    return MaintenanceDeadLetterInspection(
        entry=entry,
        original_job=context.original_job,
        source_request=context.source_request,
        source_payload=None,
        idempotency_keys=identities,
        effect_identities=identities,
        source_identity=source_identity,
        retryable=retryable,
        outcome_class=outcome_class,
        recommended_action=recommended_action,
        error_history=errors,
    )


def _source_identity(
    request: MaintenanceJobRequest | None,
    job: MaintenanceJobSnapshot | None,
) -> str:
    source = request or (
        MaintenanceJobRequest(
            kind=job.kind,
            requested_by=job.requested_by,
            source_id=job.source_id,
            limit=job.limit,
            force=job.force,
        )
        if job is not None
        else None
    )
    if source is None:
        return "unavailable"
    return ":".join(
        (
            source.kind.value,
            source.source_id,
            str(source.limit),
            "1" if source.force else "0",
        )
    )
