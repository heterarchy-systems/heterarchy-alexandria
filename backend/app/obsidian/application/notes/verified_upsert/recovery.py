"""Recover verified-upsert source and projection outcomes from exact evidence."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.obsidian.application.notes.verified_upsert.checkpoints import (
    VerifiedUpsertCheckpoints,
)
from app.obsidian.application.notes.verified_upsert.mapping import EvidenceMapper
from app.obsidian.application.notes.verified_upsert.obsidian_verified_upsert_policy import (
    verified_request_matches_note,
)
from app.obsidian.application.notes.verified_upsert.readback import (
    VerifiedUpsertReadback,
)
from app.obsidian.application.vault.index_errors import (
    index_error_code,
)
from app.obsidian.domain.contracts.obsidian_verified_upsert import (
    ObsidianVerifiedCheckpointState,
    ObsidianVerifiedProjectionStatus,
    ObsidianVerifiedUpsertCheckpoint,
    ObsidianVerifiedUpsertOperation,
    ObsidianVerifiedUpsertRequest,
    ObsidianVerifiedUpsertResult,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
    ObsidianNoteWriteResult,
)
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianIndexErrorCode
from app.obsidian.domain.verified_upsert_exceptions import (
    ObsidianVerifiedUpsertRecoveryRequiredError,
)
from app.obsidian.infrastructure.obsidian_checkpoint_run_store import (
    ObsidianCheckpointRunStore,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianDomainError,
    ObsidianIdentityConflictError,
    ObsidianValidationError,
    ObsidianWriteConflictError,
)


class VerifiedUpsertRecovery:
    """Own checkpoint recovery and compensation after one admitted mutation."""

    def __init__(
        self,
        readback: VerifiedUpsertReadback,
        checkpoints: VerifiedUpsertCheckpoints,
        mapper: EvidenceMapper,
        rollback_projection: Callable[[], Awaitable[None]],
    ) -> None:
        """Bind existing recovery collaborators and the caller-owned rollback."""
        self._readback = readback
        self._checkpoints = checkpoints
        self._mapper = mapper
        self._rollback_projection = rollback_projection

    async def recover_checkpoint(
        self,
        request: ObsidianVerifiedUpsertRequest,
        checkpoint: ObsidianVerifiedUpsertCheckpoint,
        store: ObsidianCheckpointRunStore,
        checkpoint_key: str,
    ) -> ObsidianVerifiedUpsertResult | None:
        """Resolve durable intent by exact readback before permitting a retry."""
        try:
            note = await self._readback.read_path_if_present(checkpoint.canonical_path)
        except ObsidianValidationError as error:
            if (
                checkpoint.state is ObsidianVerifiedCheckpointState.COMPLETED
                and index_error_code(error)
                in {
                    ObsidianIndexErrorCode.INVALID_CONTENT_HASH,
                    ObsidianIndexErrorCode.INVALID_CONTENT_INTEGRITY,
                }
            ):
                raise ObsidianWriteConflictError(
                    "OBSIDIAN_WRITE_CONFLICT: completed replay source integrity drifted",
                    current_content_hash=None,
                ) from error
            raise
        if checkpoint.state is ObsidianVerifiedCheckpointState.COMPLETED:
            if note is None or checkpoint.note_id != note.note_id:
                raise ObsidianWriteConflictError(
                    "OBSIDIAN_WRITE_CONFLICT: completed replay source is missing "
                    "or has a different note id",
                    current_content_hash=None,
                )
            if checkpoint.content_hash != note.content_hash:
                raise ObsidianWriteConflictError(
                    "OBSIDIAN_WRITE_CONFLICT: completed replay source hash drifted",
                    current_content_hash=None,
                )
            if not verified_request_matches_note(request=request, note=note):
                raise ObsidianWriteConflictError(
                    "OBSIDIAN_WRITE_CONFLICT: completed replay source payload drifted",
                    current_content_hash=None,
                )
            return self._mapper.from_note(
                request=request,
                note=note,
                operation=ObsidianVerifiedUpsertOperation.IDEMPOTENT_REPLAY,
                warnings=("durable_replay_readback_verified",),
            )

        if (
            checkpoint.state is ObsidianVerifiedCheckpointState.UNKNOWN_OUTCOME
            and "SOURCE_WRITE_OUTCOME_UNKNOWN" in checkpoint.warnings
        ):
            raise ObsidianVerifiedUpsertRecoveryRequiredError(
                idempotency_key=request.idempotency_key,
                canonical_path=checkpoint.canonical_path,
            )

        if note is None:
            if checkpoint.state is ObsidianVerifiedCheckpointState.INTENT_RECORDED:
                return None
            raise ObsidianVerifiedUpsertRecoveryRequiredError(
                idempotency_key=request.idempotency_key,
                canonical_path=checkpoint.canonical_path,
            )
        if (
            checkpoint.target_note_id is not None
            and checkpoint.target_note_id != note.note_id
        ):
            raise ObsidianIdentityConflictError(
                operation="verified_upsert_recovery",
                requested_note_id=checkpoint.target_note_id,
                requested_path=checkpoint.canonical_path,
                id_target_path=checkpoint.canonical_path,
                path_target_id=note.note_id,
                recommended_operation="resolve_identity",
            )
        if not verified_request_matches_note(request=request, note=note):
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: unknown-outcome readback found a "
                "different canonical source",
                current_content_hash=None,
            )
        result = self._mapper.from_note(
            request=request,
            note=note,
            operation=(
                ObsidianVerifiedUpsertOperation.CREATED
                if checkpoint.target_note_id is None
                else ObsidianVerifiedUpsertOperation.UPDATED
            ),
            warnings=("unknown_outcome_readback_verified",),
        )
        await self._checkpoints.save_completed(
            store=store,
            checkpoint_key=checkpoint_key,
            request=request,
            request_hash=checkpoint.request_hash,
            note=note,
            warnings=result.warnings,
        )
        return result

    async def resolve_write_error(
        self,
        request: ObsidianVerifiedUpsertRequest,
        checkpoint_key: str,
        store: ObsidianCheckpointRunStore,
        intent: ObsidianVerifiedUpsertCheckpoint,
        error: Exception,
    ) -> ObsidianVerifiedUpsertResult:
        """Read exact source state after a low-level write failure."""
        await self._rollback_projection_safely()
        try:
            note = await self._readback.read_path_if_present(intent.canonical_path)
        except (OSError, ObsidianDomainError) as read_error:
            await self._checkpoints.save_unknown(
                store=store,
                checkpoint_key=checkpoint_key,
                intent=intent,
                note=None,
                warning="source_readback_failed",
            )
            raise ObsidianValidationError(
                "VERIFIED_UPSERT_OUTCOME_UNKNOWN: source write and exact "
                "readback both require recovery"
            ) from read_error
        if note is not None and verified_request_matches_note(
            request=request,
            note=note,
        ):
            source_write_unknown = isinstance(error, OSError)
            warning_code = (
                "SOURCE_WRITE_OUTCOME_UNKNOWN"
                if source_write_unknown
                else "write_error_readback_verified"
            )
            await self._checkpoints.save_unknown(
                store=store,
                checkpoint_key=checkpoint_key,
                intent=intent,
                note=note,
                warning=warning_code,
            )
            return self._mapper.projection_failed(
                self._mapper.from_note(
                    request=request,
                    note=note,
                    operation=(
                        ObsidianVerifiedUpsertOperation.CREATED
                        if intent.target_note_id is None
                        else ObsidianVerifiedUpsertOperation.UPDATED
                    ),
                    warnings=(warning_code,),
                ),
                error_code="PROJECTION_WRITE_FAILED",
                storage_status=(
                    ObsidianVerifiedProjectionStatus.UNKNOWN
                    if source_write_unknown
                    else ObsidianVerifiedProjectionStatus.VERIFIED
                ),
                readback_verified=True,
            )
        await self._checkpoints.save_unknown(
            store=store,
            checkpoint_key=checkpoint_key,
            intent=intent,
            note=note,
            warning="write_error_readback_drift",
        )
        raise ObsidianValidationError(
            "VERIFIED_UPSERT_OUTCOME_UNKNOWN: source mutation outcome needs "
            "durable recovery readback"
        ) from error

    async def projection_commit_failed(
        self,
        request: ObsidianVerifiedUpsertRequest,
        write_result: ObsidianNoteWriteResult,
        intent: ObsidianVerifiedUpsertCheckpoint,
        store: ObsidianCheckpointRunStore,
        checkpoint_key: str,
        error: Exception,
    ) -> ObsidianVerifiedUpsertResult:
        """Record an unknown outcome: the file may be written, its projection is not."""
        await self._rollback_projection_safely()
        source_readback: ObsidianNote | None = None
        try:
            candidate = await self._readback.read_path_if_present(
                write_result.note.relative_path
            )
            if candidate is not None and verified_request_matches_note(
                request=request,
                note=candidate,
            ):
                source_readback = candidate
        except OSError, ObsidianDomainError:
            source_readback = None
        evidence_note = source_readback or write_result.note
        await self._checkpoints.save_unknown(
            store=store,
            checkpoint_key=checkpoint_key,
            intent=intent,
            note=evidence_note,
            warning="projection_commit_failed",
        )
        return self._mapper.projection_failed(
            self._mapper.from_note(
                request=request,
                note=evidence_note,
                operation=self._mapper.operation_from_write_result(
                    write_result.operation
                ),
                warnings=("projection_commit_failed", str(error)),
            ),
            error_code="PROJECTION_COMMIT_FAILED",
            storage_status=ObsidianVerifiedProjectionStatus.VERIFIED,
            readback_verified=source_readback is not None,
        )

    async def _rollback_projection_safely(self) -> None:
        """Rollback projection after a failure without masking its root cause."""
        try:
            await self._rollback_projection()
        except Exception:
            # The original projection failure remains authoritative; checkpoints
            # keep the source outcome recoverable.
            return
