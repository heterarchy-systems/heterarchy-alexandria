"""Bounded inspect, retry, reconcile, and retire operations for maintenance DLQ."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

from app.obsidian.domain.contracts.obsidian_batch_contracts import (
    BatchValidationError,
    BatchWriteOperation,
)
from app.obsidian.domain.entities.obsidian_mutation_outcome import (
    ObsidianMutationOutcome,
)
from app.obsidian.domain.event_enum.obsidian_mutation_enums import (
    ObsidianMutationOutcomeStatus,
)
from app.operations.application.dlq.archive_codec import ArchiveCodec
from app.operations.application.dlq.contracts import (
    ArchiveReader,
    ArchiveWriter,
    BatchIdentity,
    NoteOutcomeReader,
    PayloadReader,
)
from app.operations.application.dlq.live_inspection import LiveInspection
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterNotFoundError,
    MaintenanceDeadLetterNotRetryableError,
    MaintenanceDeadLetterReader,
    MaintenanceDeadLetterWriter,
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterInspection,
    MaintenanceDeadLetterReconcileItem,
    MaintenanceDeadLetterReconcileResult,
    MaintenanceDeadLetterRetireResult,
    MaintenanceDeadLetterRetryResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterOutcomeClass,
    MaintenanceDeadLetterRecommendedAction,
    MaintenanceDeadLetterRetirementClassification,
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.shared.types.extra_types import JSONValue


class MaintenanceDeadLetterLifecycleService:
    """Apply evidence gates around the existing Redis queue and note receipts."""

    def __init__(
        self,
        reader: MaintenanceDeadLetterReader,
        writer: MaintenanceDeadLetterWriter,
        archive_namespace: str,
        payload_reader: PayloadReader | None = None,
        archive_writer: ArchiveWriter | None = None,
        archive_reader: ArchiveReader | None = None,
        note_outcome_reader: NoteOutcomeReader | None = None,
        batch_identity: BatchIdentity | None = None,
    ) -> None:
        """Bind bounded DLQ coordination to its existing effect owners.

        Args:
            reader: Retained dead-letter evidence capability.
            writer: Retry and retirement mutation capability.
            archive_namespace: DLQ stream identity used to derive archive IDs.
            payload_reader: Optional reader for staged batch payloads.
            archive_writer: Optional insert-if-absent retirement archive writer.
            archive_reader: Optional reader for persisted archive winners.
            note_outcome_reader: Optional canonical note receipt reader.
            batch_identity: Optional batch operation identity resolver.
        """
        if not archive_namespace.strip():
            raise ValueError("archive_namespace must not be blank")
        self._reader = reader
        self._writer = writer
        self._archive_namespace = archive_namespace.strip()
        self._archive_writer = archive_writer
        self._archive_reader = archive_reader
        self._note_outcome_reader = note_outcome_reader
        self._live_inspection = LiveInspection(
            payload_reader=payload_reader, batch_identity=batch_identity
        )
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
            return await self._live_inspection.inspect(context)
        archive_id = self.archive_id(normalized_entry_id)
        archive = await self._read_archive(archive_id)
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
        if (
            inspection.entry.kind is MaintenanceJobKind.BATCH_NOTE_WRITE
            and not inspection.retired
        ):
            reconciliation = await self.reconcile(entry_id)
            retryable = reconciliation.retryable
            outcome_class = reconciliation.outcome_class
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
        """Compare retained batch operations with canonical note receipts.

        Args:
            entry_id: Dead-letter entry whose source operations are examined.

        Returns:
            Per-item evidence and the bounded recommendation.
        """
        inspection = await self.inspect(entry_id)
        if inspection.entry.kind is not MaintenanceJobKind.BATCH_NOTE_WRITE:
            return MaintenanceDeadLetterReconcileResult(
                entry_id=inspection.entry.entry_id,
                job_id=inspection.entry.job_id,
                outcome_class=inspection.outcome_class,
                retryable=inspection.retryable,
                recommended_action=inspection.recommended_action,
            )
        payload = inspection.source_payload
        if payload is None:
            return MaintenanceDeadLetterReconcileResult(
                entry_id=inspection.entry.entry_id,
                job_id=inspection.entry.job_id,
                outcome_class=MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.RETAIN_AND_REVIEW_SOURCE,
                source_available=False,
            )
        raw_operations = payload.get("operations")
        if not isinstance(raw_operations, Sequence) or isinstance(
            raw_operations, str | bytes
        ):
            return MaintenanceDeadLetterReconcileResult(
                entry_id=inspection.entry.entry_id,
                job_id=inspection.entry.job_id,
                outcome_class=MaintenanceDeadLetterOutcomeClass.NON_RETRYABLE,
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.RETIRE_INVALID_SOURCE,
                source_available=False,
            )
        if self._note_outcome_reader is None:
            return MaintenanceDeadLetterReconcileResult(
                entry_id=inspection.entry.entry_id,
                job_id=inspection.entry.job_id,
                outcome_class=MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
                retryable=False,
                recommended_action=MaintenanceDeadLetterRecommendedAction.WIRE_NOTE_RECEIPT_READER,
            )
        items: list[MaintenanceDeadLetterReconcileItem] = []
        has_unknown = False
        has_conflict = False
        has_pending = False
        for index, raw_operation in enumerate(raw_operations):
            try:
                operation = BatchWriteOperation.from_payload(raw_operation)
                idempotency_key, effect_identity = self._live_inspection.identity_for(
                    operation
                )
            except BatchValidationError, TypeError, ValueError:
                has_unknown = True
                items.append(
                    MaintenanceDeadLetterReconcileItem(
                        index=index,
                        idempotency_key="",
                        effect_identity="",
                        status=MaintenanceDeadLetterOutcomeClass.NON_RETRYABLE.value,
                        evidence=("source_operation_invalid",),
                    )
                )
                continue
            try:
                outcome = await self._note_outcome_reader(idempotency_key)
            except (OSError, RuntimeError, ValueError) as exc:
                has_unknown = True
                items.append(
                    MaintenanceDeadLetterReconcileItem(
                        index=index,
                        idempotency_key=idempotency_key,
                        effect_identity=effect_identity,
                        status=ObsidianMutationOutcomeStatus.UNKNOWN.value,
                        evidence=("receipt_reader_failed", type(exc).__name__),
                    )
                )
                continue
            items.append(
                _reconcile_item(
                    index=index,
                    idempotency_key=idempotency_key,
                    effect_identity=effect_identity,
                    outcome=outcome,
                )
            )
            if outcome.status in {
                ObsidianMutationOutcomeStatus.UNKNOWN,
                ObsidianMutationOutcomeStatus.RECONCILIATION_REQUIRED,
            }:
                has_unknown = True
            elif outcome.status is ObsidianMutationOutcomeStatus.CONFLICTED:
                has_conflict = True
            elif outcome.status is ObsidianMutationOutcomeStatus.NOT_COMMITTED:
                has_pending = True
        if has_unknown:
            outcome_class = MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME
            retryable = False
            action = MaintenanceDeadLetterRecommendedAction.RECONCILE_UNKNOWN_ITEMS
        elif has_conflict:
            outcome_class = MaintenanceDeadLetterOutcomeClass.CONFLICT
            retryable = False
            action = MaintenanceDeadLetterRecommendedAction.RETIRE_CONFLICTED_ITEMS
        elif has_pending:
            outcome_class = MaintenanceDeadLetterOutcomeClass.DEFINITIVE_FAILURE
            retryable = True
            action = MaintenanceDeadLetterRecommendedAction.RETRY_SAME_IDENTITY
        else:
            outcome_class = MaintenanceDeadLetterOutcomeClass.OBSOLETE
            retryable = False
            action = MaintenanceDeadLetterRecommendedAction.RETIRE_ALREADY_APPLIED
        return MaintenanceDeadLetterReconcileResult(
            entry_id=inspection.entry.entry_id,
            job_id=inspection.entry.job_id,
            outcome_class=outcome_class,
            retryable=retryable,
            items=tuple(items),
            recommended_action=action,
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
        archive = await self._read_archive(archive_id)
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
            inspection = await self._live_inspection.inspect(reserved)
            archive_body = self._archive_codec.encode(
                inspection=inspection,
                archive_id=archive_id,
                reason=normalized_reason,
                classification=classification,
                retired_by=actor,
                retired_at=datetime.now(UTC),
            )
            writer = self._archive_writer
            if writer is None:
                raise MaintenanceQueueUnavailableError(
                    "DLQ retirement archive writer is not configured"
                )
            inserted = await writer(archive_id, archive_body)
            if inserted:
                archive = archive_body
            else:
                try:
                    archive = await self._read_archive(archive_id)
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

    async def _read_archive(self, archive_id: str) -> dict[str, JSONValue] | None:
        """Read the persisted archive through its existing optional owner.

        Args:
            archive_id: Stable archive identity.

        Returns:
            Persisted body, or None when absent or no reader is configured.
        """
        if self._archive_reader is None:
            return None
        return await self._archive_reader(archive_id)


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


def _reconcile_item(
    index: int,
    idempotency_key: str,
    effect_identity: str,
    outcome: ObsidianMutationOutcome,
) -> MaintenanceDeadLetterReconcileItem:
    """Capture a canonical note receipt for one retained source operation.

    Args:
        index: Original operation position.
        idempotency_key: Stable note mutation key.
        effect_identity: Stable source effect identity.
        outcome: Canonical note mutation receipt.

    Returns:
        Immutable per-item reconciliation evidence.
    """
    return MaintenanceDeadLetterReconcileItem(
        index=index,
        idempotency_key=idempotency_key,
        effect_identity=effect_identity,
        status=outcome.status.value,
        evidence=outcome.evidence,
        canonical_path=outcome.canonical_path,
        content_hash=outcome.content_hash,
    )
