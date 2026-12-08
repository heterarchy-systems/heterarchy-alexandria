"""Pure DLQ reconcile verdicts derived from retained inspection evidence."""

from __future__ import annotations

from dataclasses import dataclass

from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterInspection,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterOutcomeClass,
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
) -> ReconcileVerdict:
    """Project one live or archived DLQ inspection into a reconcile verdict.

    Args:
        inspection: Live or archived evidence for one dead-letter entry.

    Returns:
        Bounded reconcile verdict without mutating queue state.
    """
    return ReconcileVerdict(
        outcome_class=inspection.outcome_class,
        retryable=inspection.retryable,
        recommended_action=inspection.recommended_action,
        source_available=inspection.source_request is not None or inspection.retired,
    )
