"""Bounded inspect, retry, reconcile, and retire operations for maintenance DLQ."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime

from app.operations.application.dlq.archive_codec import ArchiveCodec
from app.operations.application.dlq.contracts import (
    ArchiveReader,
    ArchiveWriter,
)
from app.operations.application.dlq.live_inspection import LiveInspection
from app.operations.application.dlq.reconcile_verdict import reconcile_source
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterNotFoundError,
    MaintenanceDeadLetterNotRetryableError,
    MaintenanceDeadLetterReader,
    MaintenanceDeadLetterWriter,
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterInspection,
    MaintenanceDeadLetterReconcileResult,
    MaintenanceDeadLetterRetireResult,
    MaintenanceDeadLetterRetryResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterRetirementClassification,
    MaintenanceJobStatus,
)


class MaintenanceDeadLetterLifecycleService:
    """Apply evidence gates around the existing Redis queue and archive store."""

    def __init__(
        self,
        reader: MaintenanceDeadLetterReader,
        writer: MaintenanceDeadLetterWriter,
        archive_namespace: str,
        archive_writer: ArchiveWriter,
        archive_reader: ArchiveReader,
    ) -> None:
        """Bind bounded DLQ coordination to its existing effect owners.

        Args:
            reader: Retained dead-letter evidence capability.
            writer: Retry and retirement mutation capability.
            archive_namespace: DLQ stream identity used to derive archive IDs.
            archive_writer: Insert-if-absent retirement archive writer.
            archive_reader: Reader for persisted archive winners.
        """
        if not archive_namespace.strip():
            raise ValueError("archive_namespace must not be blank")
        self._reader = reader
        self._writer = writer
        self._archive_namespace = archive_namespace.strip()
        self._archive_writer = archive_writer
        self._archive_reader = archive_reader
        self._live_inspection = LiveInspection()
        self._archive_codec = ArchiveCodec()

    async def inspect(self, entry_id: str) -> MaintenanceDeadLetterInspection:
        """Read live or archived evidence without mutating the queue.

        Args:
            entry_id: Exact dead-letter stream entry identifier.

        Returns:
            Typed live or historical inspection.
        """
        normalized_entry_id = _entry_id(entry_id)
        context = await self._reader.get_dead_letter(normalized_entry_id)
        if context is not None:
            return self._live_inspection.inspect(context)
        archive_id = self.archive_id(normalized_entry_id)
        archive = await self._archive_reader(archive_id)
        if archive is None:
            raise MaintenanceDeadLetterNotFoundError("dead-letter entry was not found")
        return self._archive_codec.decode_inspection(
            archive=archive, archive_id=archive_id
        )

    async def retry(
        self,
        entry_id: str,
        dry_run: bool,
        reason: str,
    ) -> MaintenanceDeadLetterRetryResult:
        """Preview or perform an evidence-approved same-identity retry.

        Args:
            entry_id: Dead-letter entry to inspect.
            dry_run: Return eligibility without applying the transition.
            reason: Nonblank retry justification.

        Returns:
            Eligibility and the observed retry outcome.
        """
        normalized_reason = _reason(value=reason, field="retry reason")
        inspection = await self.inspect(entry_id)
        retryable = inspection.retryable
        outcome_class = inspection.outcome_class
        if inspection.retired:
            return MaintenanceDeadLetterRetryResult(
                entry_id=inspection.entry.entry_id,
                job_id=inspection.entry.job_id,
                dry_run=dry_run,
                retryable=False,
                status=(
                    inspection.original_job.status
                    if inspection.original_job is not None
                    else None
                ),
                snapshot=inspection.original_job,
                reason=normalized_reason,
                outcome_class=outcome_class,
            )
        if not retryable:
            if (
                inspection.entry.lifecycle.startswith("RETRIED:")
                and inspection.original_job is not None
            ):
                return MaintenanceDeadLetterRetryResult(
                    entry_id=inspection.entry.entry_id,
                    job_id=inspection.entry.job_id,
                    dry_run=dry_run,
                    retryable=False,
                    status=inspection.original_job.status,
                    snapshot=inspection.original_job,
                    reason=normalized_reason,
                    outcome_class=outcome_class,
                )
            raise MaintenanceDeadLetterNotRetryableError(
                f"dead-letter outcome is {outcome_class.value}"
            )
        if dry_run:
            return MaintenanceDeadLetterRetryResult(
                entry_id=inspection.entry.entry_id,
                job_id=inspection.entry.job_id,
                dry_run=True,
                retryable=True,
                status=MaintenanceJobStatus.FAILED,
                snapshot=inspection.original_job,
                reason=normalized_reason,
                outcome_class=outcome_class,
            )
        snapshot = await self._writer.retry_dead_letter(
            entry_id=inspection.entry.entry_id,
            reason=normalized_reason,
        )
        return MaintenanceDeadLetterRetryResult(
            entry_id=inspection.entry.entry_id,
            job_id=inspection.entry.job_id,
            dry_run=False,
            retryable=True,
            status=snapshot.status,
            snapshot=snapshot,
            reason=normalized_reason,
            outcome_class=outcome_class,
        )

    async def reconcile(self, entry_id: str) -> MaintenanceDeadLetterReconcileResult:
        """Reconcile retained dead-letter source evidence without mutating the queue.

        Args:
            entry_id: Dead-letter entry whose retained evidence is examined.

        Returns:
            Reconciliation verdict and bounded recommendation.
        """
        inspection = await self.inspect(entry_id)
        verdict = reconcile_source(inspection)
        return MaintenanceDeadLetterReconcileResult(
            entry_id=inspection.entry.entry_id,
            job_id=inspection.entry.job_id,
            outcome_class=verdict.outcome_class,
            retryable=verdict.retryable,
            items=(),
            recommended_action=verdict.recommended_action,
            source_available=verdict.source_available,
        )

    async def retire(
        self,
        entry_id: str,
        reason: str,
        classification: MaintenanceDeadLetterRetirementClassification,
        retired_by: str,
    ) -> MaintenanceDeadLetterRetireResult:
        """Retire an exact entry using the winning archive as response authority.

        Args:
            entry_id: Dead-letter stream entry to reserve and clean.
            reason: Nonblank retirement justification.
            classification: Operator-selected retirement classification.
            retired_by: Nonblank operator identity.

        Returns:
            Archived retirement metadata with the observed cleanup outcome.

        Raises:
            MaintenanceQueueUnavailableError: When winner evidence cannot be read.
        """
        normalized_reason = _reason(value=reason, field="retirement reason")
        actor = _reason(value=retired_by, field="retired_by")
        if not isinstance(
            classification, MaintenanceDeadLetterRetirementClassification
        ):
            classification = MaintenanceDeadLetterRetirementClassification(
                classification
            )
        normalized_entry_id = _entry_id(entry_id)
        archive_id = self.archive_id(normalized_entry_id)
        archive = await self._archive_reader(archive_id)
        context = await self._reader.get_dead_letter(normalized_entry_id)
        if archive is not None and context is None:
            return self._archive_codec.decode_retirement(
                archive=archive, archive_id=archive_id
            )
        if context is None:
            raise MaintenanceDeadLetterNotFoundError("dead-letter entry was not found")
        reserved = await self._writer.reserve_dead_letter_retirement(
            normalized_entry_id
        )
        if archive is None:
            inspection = self._live_inspection.inspect(reserved)
            archive_body = self._archive_codec.encode(
                inspection=inspection,
                archive_id=archive_id,
                reason=normalized_reason,
                classification=classification,
                retired_by=actor,
                retired_at=datetime.now(UTC),
            )
            inserted = await self._archive_writer(archive_id, archive_body)
            if inserted:
                archive = archive_body
            else:
                try:
                    archive = await self._archive_reader(archive_id)
                except OSError as exc:
                    raise MaintenanceQueueUnavailableError(
                        "DLQ retirement archive winner is unreadable"
                    ) from exc
            if archive is None:
                raise MaintenanceQueueUnavailableError(
                    "DLQ retirement archive winner is unavailable"
                )
        retirement = self._archive_codec.decode_retirement(
            archive=archive, archive_id=archive_id
        )
        try:
            await self._writer.finalize_dead_letter_retirement(
                entry_id=normalized_entry_id,
                source_stream_id=reserved.entry.source_stream_id,
                job_id=reserved.entry.job_id,
            )
        except MaintenanceQueueUnavailableError:
            return replace(retirement, retired=False, pending_cleanup=True)
        return retirement

    def archive_id(self, entry_id: str) -> str:
        """Derive the stable archive identity in this DLQ namespace.

        Args:
            entry_id: Normalized dead-letter stream entry identifier.

        Returns:
            Namespaced UUID archive identifier.
        """
        return uuid.uuid5(
            namespace=uuid.NAMESPACE_URL,
            name=f"alexandria:maintenance-dlq:{self._archive_namespace}:{entry_id}",
        ).hex


def _entry_id(entry_id: str) -> str:
    """Normalize and validate one dead-letter identity.

    Args:
        entry_id: Caller-supplied stream entry identifier.

    Returns:
        Nonblank identifier within the supported bound.
    """
    normalized = entry_id.strip()
    if not normalized or len(normalized) > 128:
        raise ValueError("dead-letter entry_id must contain 1..128 characters")
    return normalized


def _reason(value: str, field: str) -> str:
    """Normalize and validate a bounded operator field.

    Args:
        value: Caller-supplied justification or operator identity.
        field: Field label included in validation errors.

    Returns:
        Nonblank field value within the supported bound.
    """
    normalized = value.strip()
    if not normalized or len(normalized) > 500:
        raise ValueError(f"{field} must contain 1..500 characters")
    return normalized
