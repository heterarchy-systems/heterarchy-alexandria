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
from app.operations.application.dlq.batch_identity import batch_operation_identity
from app.operations.application.dlq.contracts import (
    ArchiveReader,
    ArchiveWriter,
    NoteOutcomeReader,
    PayloadReader,
)
from app.operations.application.dlq.live_inspection import LiveInspection
from app.operations.application.dlq.reconcile_verdict import (
    ReconcileVerdict,
    classify_receipts,
    reconcile_source,
)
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
        payload_reader: PayloadReader,
        archive_writer: ArchiveWriter,
        archive_reader: ArchiveReader,
        note_outcome_reader: NoteOutcomeReader,
    ) -> None:
        """Bind bounded DLQ coordination to its existing effect owners.

        Args:
            reader: Retained dead-letter evidence capability.
            writer: Retry and retirement mutation capability.
            archive_namespace: DLQ stream identity used to derive archive IDs.
            payload_reader: Reader for staged batch payloads.
            archive_writer: Insert-if-absent retirement archive writer.
            archive_reader: Reader for persisted archive winners.
            note_outcome_reader: Canonical note receipt reader.
        """
        if not archive_namespace.strip():
            raise ValueError("archive_namespace must not be blank")
        self._reader = reader
        self._writer = writer
        self._archive_namespace = archive_namespace.strip()
        self._archive_writer = archive_writer
        self._archive_reader = archive_reader
        self._note_outcome_reader = note_outcome_reader
        self._live_inspection = LiveInspection(payload_reader=payload_reader)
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
        items: tuple[MaintenanceDeadLetterReconcileItem, ...] = ()
        source = reconcile_source(inspection)
        if isinstance(source, ReconcileVerdict):
            verdict = source
        else:
            items = await self._receipt_items(source)
            verdict = classify_receipts(items)
        return MaintenanceDeadLetterReconcileResult(
            entry_id=inspection.entry.entry_id,
            job_id=inspection.entry.job_id,
            outcome_class=verdict.outcome_class,
            retryable=verdict.retryable,
            items=items,
            recommended_action=verdict.recommended_action,
            source_available=verdict.source_available,
        )

    async def _receipt_items(
        self, raw_operations: Sequence[JSONValue]
    ) -> tuple[MaintenanceDeadLetterReconcileItem, ...]:
        """Read the canonical receipt for each retained source operation.

        Args:
            raw_operations: Retained batch operation payloads in source order.

        Returns:
            Per-operation evidence, with unreadable inputs kept as items.
        """
        items: list[MaintenanceDeadLetterReconcileItem] = []
        for index, raw_operation in enumerate(raw_operations):
            try:
                operation = BatchWriteOperation.from_payload(raw_operation)
                idempotency_key, effect_identity = batch_operation_identity(operation)
            except BatchValidationError, TypeError, ValueError:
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
        return tuple(items)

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
            inspection = await self._live_inspection.inspect(reserved)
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
