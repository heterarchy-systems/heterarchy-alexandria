"""Maintenance route exception mapping contracts."""

from fastapi import status

from app.operations.application.maintenance_batch_note_write_service import (
    MaintenanceBatchWritePayloadTooLargeError,
)
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterLifecycleConflictError,
    MaintenanceDeadLetterNotFoundError,
    MaintenanceDeadLetterNotRetryableError,
    MaintenanceDeadLetterSourceGoneError,
    MaintenanceQueueUnavailableError,
)
from app.shared.exceptions.exception_decorators import RouteExceptionStatusMapping

_QUEUE_UNAVAILABLE = (
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "Redis maintenance queue is unavailable",
)
_DEAD_LETTER_NOT_FOUND = (
    status.HTTP_404_NOT_FOUND,
    "Dead-letter entry was not found",
)

MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING: RouteExceptionStatusMapping = {
    MaintenanceQueueUnavailableError: _QUEUE_UNAVAILABLE,
}

MAINTENANCE_BATCH_WRITE_ROUTE_EXCEPTION_MAPPING: RouteExceptionStatusMapping = {
    MaintenanceBatchWritePayloadTooLargeError: status.HTTP_400_BAD_REQUEST,
    MaintenanceQueueUnavailableError: _QUEUE_UNAVAILABLE,
}

MAINTENANCE_DEAD_LETTER_ROUTE_EXCEPTION_MAPPING: RouteExceptionStatusMapping = {
    MaintenanceDeadLetterNotFoundError: _DEAD_LETTER_NOT_FOUND,
    MaintenanceQueueUnavailableError: _QUEUE_UNAVAILABLE,
}

MAINTENANCE_DEAD_LETTER_RETRY_ROUTE_EXCEPTION_MAPPING: RouteExceptionStatusMapping = {
    MaintenanceDeadLetterNotFoundError: _DEAD_LETTER_NOT_FOUND,
    MaintenanceDeadLetterNotRetryableError: status.HTTP_409_CONFLICT,
    MaintenanceDeadLetterSourceGoneError: status.HTTP_409_CONFLICT,
    MaintenanceDeadLetterLifecycleConflictError: status.HTTP_409_CONFLICT,
    MaintenanceQueueUnavailableError: _QUEUE_UNAVAILABLE,
}

MAINTENANCE_DEAD_LETTER_RETIRE_ROUTE_EXCEPTION_MAPPING: RouteExceptionStatusMapping = {
    MaintenanceDeadLetterNotFoundError: _DEAD_LETTER_NOT_FOUND,
    MaintenanceDeadLetterLifecycleConflictError: status.HTTP_409_CONFLICT,
    MaintenanceQueueUnavailableError: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Maintenance DLQ archive or Redis cleanup is unavailable",
    ),
}

MAINTENANCE_DEAD_LETTER_REPLAY_ROUTE_EXCEPTION_MAPPING: RouteExceptionStatusMapping = {
    MaintenanceDeadLetterNotFoundError: _DEAD_LETTER_NOT_FOUND,
    MaintenanceDeadLetterSourceGoneError: (
        status.HTTP_409_CONFLICT,
        "Dead-letter source entry is no longer available for replay",
    ),
    MaintenanceQueueUnavailableError: _QUEUE_UNAVAILABLE,
}
