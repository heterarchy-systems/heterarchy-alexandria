"""Redis-backed maintenance job lifecycle enums."""

from __future__ import annotations

from enum import StrEnum


class MaintenanceJobKind(StrEnum):
    """Maintenance operations accepted by the bounded worker."""

    EMBEDDING_REINDEX = "embedding_reindex"
    BATCH_NOTE_WRITE = "batch_note_write"


class MaintenanceJobStatus(StrEnum):
    """Observable lifecycle states for one maintenance job."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    RETRYING = "RETRYING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class MaintenanceDeadLetterOutcomeClass(StrEnum):
    """Evidence class used before a dead-letter operation is selected."""

    DEFINITIVE_FAILURE = "DEFINITIVE_FAILURE"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    CONFLICT = "CONFLICT"
    NON_RETRYABLE = "NON_RETRYABLE"
    OBSOLETE = "OBSOLETE"


class MaintenanceDeadLetterRetirementClassification(StrEnum):
    """Bounded operator classification recorded in a retirement archive."""

    OBSOLETE = "OBSOLETE"
    SUPERSEDED = "SUPERSEDED"
    INVALID_SOURCE = "INVALID_SOURCE"
    MANUAL_RECONCILED = "MANUAL_RECONCILED"
    NON_RETRYABLE = "NON_RETRYABLE"
    HISTORICAL_RESIDUAL = "HISTORICAL_RESIDUAL"


class MaintenanceDeadLetterRecommendedAction(StrEnum):
    """Existing bounded recommendations produced by DLQ evidence readers."""

    ALREADY_RETIRED = "already_retired"
    OBSERVE_ACTIVE_JOB = "observe_active_job"
    OBSERVE_ORIGINAL_JOB = "observe_original_job"
    RECONCILE_BEFORE_RETRY = "reconcile_before_retry"
    RECONCILE_MISSING_JOB = "reconcile_missing_job"
    RECONCILE_UNKNOWN_ITEMS = "reconcile_unknown_items"
    RETAIN_AND_RECONCILE_SOURCE = "retain_and_reconcile_source"
    RETAIN_AND_REVIEW_SOURCE = "retain_and_review_source"
    RETAIN_MISSING_PAYLOAD = "retain_missing_payload"
    RETIRE_ALREADY_APPLIED = "retire_already_applied"
    RETIRE_CONFLICTED_ITEMS = "retire_conflicted_items"
    RETIRE_INVALID_SOURCE = "retire_invalid_source"
    RETIRE_OBSOLETE_ENTRY = "retire_obsolete_entry"
    RETRY_SAME_IDENTITY = "retry_same_identity"
    WIRE_NOTE_RECEIPT_READER = "wire_note_receipt_reader"
