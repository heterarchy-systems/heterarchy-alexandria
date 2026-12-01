"""Strict encoding and decoding for maintenance DLQ retirement archives."""

from datetime import datetime

from pydantic import ValidationError

from app.operations.application.maintenance_job_queue import (
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterInspection,
    MaintenanceDeadLetterRetireResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterOutcomeClass,
    MaintenanceDeadLetterRecommendedAction,
    MaintenanceDeadLetterRetirementClassification,
)
from app.shared.serialization.model_codec import schema_payload
from app.shared.types.extra_types import JSONObject, JSONValue

from .archive_records import entry_from_archive, job_from_archive, request_from_archive
from .archive_schemas import (
    ARCHIVE_KIND,
    ArchivedAttemptSchema,
    ArchivedJobSchema,
    ArchivedRequestSchema,
    MaintenanceDlqArchiveSchema,
)


class ArchiveCodec:
    """Own the strict DLQ archive writer and its matching strict reader."""

    def encode(
        self,
        inspection: MaintenanceDeadLetterInspection,
        archive_id: str,
        reason: str,
        classification: MaintenanceDeadLetterRetirementClassification,
        retired_by: str,
        retired_at: datetime,
    ) -> JSONObject:
        """Build every persisted field through the complete strict archive schema."""
        entry = inspection.entry
        job = inspection.original_job
        request = inspection.source_request
        archive = MaintenanceDlqArchiveSchema(
            archive_kind=ARCHIVE_KIND,
            archive_id=archive_id,
            entry_id=entry.entry_id,
            job_id=entry.job_id,
            kind=entry.kind.value,
            attempts=entry.attempts,
            failed_at=entry.failed_at.isoformat(),
            error_summary=entry.error_summary,
            source_stream_id=entry.source_stream_id,
            attempt_history=[
                ArchivedAttemptSchema(
                    attempt=item.attempt,
                    status=item.status,
                    occurred_at=item.occurred_at.isoformat(),
                    error_summary=item.error_summary,
                )
                for item in entry.attempt_history
            ],
            source_identity=inspection.source_identity,
            source_request=(
                None
                if request is None
                else ArchivedRequestSchema(
                    kind=request.kind.value,
                    requested_by=request.requested_by,
                    source_id=request.source_id,
                    limit=request.limit,
                    force=request.force,
                )
            ),
            source_payload=inspection.source_payload,
            original_job=(
                None
                if job is None
                else ArchivedJobSchema(
                    job_id=job.job_id,
                    kind=job.kind.value,
                    status=job.status.value,
                    requested_by=job.requested_by,
                    source_id=job.source_id,
                    limit=job.limit,
                    force=job.force,
                    attempts=job.attempts,
                    submitted_at=job.submitted_at.isoformat(),
                    started_at=(
                        None if job.started_at is None else job.started_at.isoformat()
                    ),
                    finished_at=(
                        None if job.finished_at is None else job.finished_at.isoformat()
                    ),
                    stream_id=job.stream_id,
                    error_summary=job.error_summary,
                )
            ),
            idempotency_keys=list(inspection.idempotency_keys),
            effect_identities=list(inspection.effect_identities),
            retryable=inspection.retryable,
            outcome_class=inspection.outcome_class.value,
            recommended_action=inspection.recommended_action,
            error_history=list(inspection.error_history),
            retirement_reason=reason,
            retirement_classification=classification.value,
            retired_by=retired_by,
            retired_at=retired_at.isoformat(),
        )
        return schema_payload(archive)

    def decode_inspection(
        self, archive: dict[str, JSONValue], archive_id: str
    ) -> MaintenanceDeadLetterInspection:
        """Decode retained archive evidence through the strict archive schema.

        Args:
            archive: Retained archive body written by `encode`.
            archive_id: Stable persisted archive identifier.

        Returns:
            Retired inspection reconstructed from the archive.

        Raises:
            MaintenanceQueueUnavailableError: When the archive violates its schema.
        """
        schema = _validated_archive(archive)
        try:
            return MaintenanceDeadLetterInspection(
                entry=entry_from_archive(schema),
                original_job=job_from_archive(schema.original_job),
                source_request=request_from_archive(schema.source_request),
                source_payload=schema.source_payload,
                idempotency_keys=tuple(schema.idempotency_keys),
                effect_identities=tuple(schema.effect_identities),
                source_identity=schema.source_identity,
                retryable=False,
                outcome_class=MaintenanceDeadLetterOutcomeClass(schema.outcome_class),
                recommended_action=MaintenanceDeadLetterRecommendedAction.ALREADY_RETIRED,
                error_history=tuple(schema.error_history),
                retired=True,
                archive_id=archive_id,
                retirement_reason=schema.retirement_reason,
                retirement_classification=MaintenanceDeadLetterRetirementClassification(
                    schema.retirement_classification
                ),
                retired_by=schema.retired_by,
                retired_at=datetime.fromisoformat(schema.retired_at),
            )
        except ValueError as exc:
            raise _malformed_archive() from exc

    def decode_retirement(
        self, archive: dict[str, JSONValue], archive_id: str
    ) -> MaintenanceDeadLetterRetireResult:
        """Decode the retirement result from the strict archive schema.

        Raises:
            MaintenanceQueueUnavailableError: When the archive violates its schema.
        """
        schema = _validated_archive(archive)
        try:
            return MaintenanceDeadLetterRetireResult(
                entry_id=schema.entry_id,
                job_id=schema.job_id,
                archive_id=archive_id,
                retired_by=schema.retired_by,
                retired_at=datetime.fromisoformat(schema.retired_at),
                reason=schema.retirement_reason,
                classification=MaintenanceDeadLetterRetirementClassification(
                    schema.retirement_classification
                ),
                retired=True,
            )
        except ValueError as exc:
            raise _malformed_archive() from exc


def _malformed_archive() -> MaintenanceQueueUnavailableError:
    """Build the fail-closed error for an archive that violates its schema."""
    return MaintenanceQueueUnavailableError(
        "DLQ retirement archive violates its schema"
    )


def _validated_archive(archive: dict[str, JSONValue]) -> MaintenanceDlqArchiveSchema:
    """Validate one retained archive body against the writer's strict schema."""
    try:
        return MaintenanceDlqArchiveSchema.model_validate(archive)
    except ValidationError as exc:
        raise _malformed_archive() from exc
