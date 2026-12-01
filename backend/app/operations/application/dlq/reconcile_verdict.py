"""Pure DLQ reconcile verdicts derived from retained source and receipt evidence."""

from collections.abc import Sequence
from dataclasses import dataclass

from app.obsidian.domain.event_enum.obsidian_mutation_enums import (
    ObsidianMutationOutcomeStatus,
)
from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterInspection,
    MaintenanceDeadLetterReconcileItem,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterOutcomeClass,
    MaintenanceDeadLetterRecommendedAction,
    MaintenanceJobKind,
)
from app.shared.types.extra_types import JSONValue

_UNKNOWN_STATUSES = frozenset(
    {
        ObsidianMutationOutcomeStatus.UNKNOWN.value,
        ObsidianMutationOutcomeStatus.RECONCILIATION_REQUIRED.value,
        MaintenanceDeadLetterOutcomeClass.NON_RETRYABLE.value,
    }
)


@dataclass(frozen=True, slots=True)
class ReconcileVerdict:
    """Bounded reconcile classification shared by every evidence path."""

    outcome_class: MaintenanceDeadLetterOutcomeClass
    retryable: bool
    recommended_action: str
    source_available: bool = True


def reconcile_source(
    inspection: MaintenanceDeadLetterInspection,
) -> Sequence[JSONValue] | ReconcileVerdict:
    """Select the retained batch operations or a verdict that needs no receipts.

    Args:
        inspection: Live or archived evidence for one dead-letter entry.

    Returns:
        Retained source operations to reconcile, or the terminal verdict when
        the entry is not a batch write or its source is missing or invalid.
    """
    if inspection.entry.kind is not MaintenanceJobKind.BATCH_NOTE_WRITE:
        return ReconcileVerdict(
            outcome_class=inspection.outcome_class,
            retryable=inspection.retryable,
            recommended_action=inspection.recommended_action,
        )
    payload = inspection.source_payload
    if payload is None:
        return ReconcileVerdict(
            outcome_class=MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
            retryable=False,
            recommended_action=MaintenanceDeadLetterRecommendedAction.RETAIN_AND_REVIEW_SOURCE,
            source_available=False,
        )
    operations = payload.get("operations")
    if not isinstance(operations, Sequence) or isinstance(operations, str | bytes):
        return ReconcileVerdict(
            outcome_class=MaintenanceDeadLetterOutcomeClass.NON_RETRYABLE,
            retryable=False,
            recommended_action=MaintenanceDeadLetterRecommendedAction.RETIRE_INVALID_SOURCE,
            source_available=False,
        )
    return operations


def classify_receipts(
    items: Sequence[MaintenanceDeadLetterReconcileItem],
) -> ReconcileVerdict:
    """Classify per-operation receipt evidence, with unknown outranking conflict.

    Args:
        items: Per-operation reconciliation evidence in source order.

    Returns:
        Unknown, conflict, retryable-pending, or already-applied verdict.
    """
    statuses = {item.status for item in items}
    if statuses & _UNKNOWN_STATUSES:
        return ReconcileVerdict(
            outcome_class=MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
            retryable=False,
            recommended_action=MaintenanceDeadLetterRecommendedAction.RECONCILE_UNKNOWN_ITEMS,
        )
    if ObsidianMutationOutcomeStatus.CONFLICTED.value in statuses:
        return ReconcileVerdict(
            outcome_class=MaintenanceDeadLetterOutcomeClass.CONFLICT,
            retryable=False,
            recommended_action=MaintenanceDeadLetterRecommendedAction.RETIRE_CONFLICTED_ITEMS,
        )
    if ObsidianMutationOutcomeStatus.NOT_COMMITTED.value in statuses:
        return ReconcileVerdict(
            outcome_class=MaintenanceDeadLetterOutcomeClass.DEFINITIVE_FAILURE,
            retryable=True,
            recommended_action=MaintenanceDeadLetterRecommendedAction.RETRY_SAME_IDENTITY,
        )
    return ReconcileVerdict(
        outcome_class=MaintenanceDeadLetterOutcomeClass.OBSOLETE,
        retryable=False,
        recommended_action=MaintenanceDeadLetterRecommendedAction.RETIRE_ALREADY_APPLIED,
    )
