"""Agent-facing verified logical note upsert over canonical Obsidian storage."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime

from app.obsidian.application.notes.verified_upsert.checkpoints import (
    _CHECKPOINT_PREFIX,
    VerifiedUpsertCheckpoints,
)
from app.obsidian.application.notes.verified_upsert.mapping import (
    EvidenceMapper,
    build_write_command,
)
from app.obsidian.application.notes.verified_upsert.obsidian_verified_upsert_policy import (
    normalize_verified_upsert_request,
    verified_request_matches_note,
    verified_upsert_request_hash,
)
from app.obsidian.application.notes.verified_upsert.readback import (
    VerifiedUpsertReadback,
)
from app.obsidian.application.notes.verified_upsert.recovery import (
    VerifiedUpsertRecovery,
)
from app.obsidian.application.service.notes.obsidian_canonical_identity_service import (
    ObsidianCanonicalIdentityService,
)
from app.obsidian.application.service.notes.obsidian_note_service import (
    ObsidianNoteService,
)
from app.obsidian.application.service.notes.obsidian_write_target_resolver import (
    replaces_context_with_other_type,
)
from app.obsidian.domain.contracts.obsidian_verified_upsert import (
    ObsidianLogicalIdentity,
    ObsidianVerifiedCheckpointState,
    ObsidianVerifiedProjectionStatus,
    ObsidianVerifiedUpsertCheckpoint,
    ObsidianVerifiedUpsertOperation,
    ObsidianVerifiedUpsertRequest,
    ObsidianVerifiedUpsertResult,
    ObsidianVerifiedUpsertSelector,
    ObsidianVerifiedUpsertVerification,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianCanonicalIdentityResult,
    ObsidianNote,
    ObsidianNoteWriteResult,
)
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianIdentityResolution
from app.obsidian.infrastructure.obsidian_checkpoint_run_store import (
    ObsidianCheckpointRunStore,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.compute.native_text_hashing import hash_text
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianDomainError,
    ObsidianIdempotencyConflictError,
    ObsidianIdentityConflictError,
    ObsidianNotFoundError,
    ObsidianValidationError,
    ObsidianWriteConflictError,
)


class ObsidianVerifiedUpsertService:
    """Coordinate logical identity, canonical write, readback, and replay fencing."""

    def __init__(
        self,
        note_service: ObsidianNoteService,
        canonical_identity_service: ObsidianCanonicalIdentityService,
        vault_config_store: ObsidianVaultConfigStore,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
        commit_projection: Callable[[], Awaitable[None]],
        rollback_projection: Callable[[], Awaitable[None]],
    ) -> None:
        mapper = EvidenceMapper()
        self._note_service = note_service
        self._canonical_identity_service = canonical_identity_service
        self._index_maintenance_coordinator = index_maintenance_coordinator
        self._commit_projection = commit_projection
        self._mapper = mapper
        self._checkpoints = VerifiedUpsertCheckpoints(
            vault_config_store=vault_config_store,
            mapper=mapper,
        )
        self._readback = VerifiedUpsertReadback(
            reader=note_service.reader,
            readback=note_service.readback,
            canonical_identity_service=canonical_identity_service,
            mapper=mapper,
        )
        self._recovery = VerifiedUpsertRecovery(
            readback=self._readback,
            checkpoints=self._checkpoints,
            mapper=mapper,
            rollback_projection=rollback_projection,
        )

    async def upsert(
        self,
        request: ObsidianVerifiedUpsertRequest,
    ) -> ObsidianVerifiedUpsertResult:
        """Perform one serialized logical upsert with durable replay fencing."""
        async with self._index_maintenance_coordinator.operation(
            "obsidian_verified_upsert",
            wait=True,
        ):
            return await self._upsert_serialized(request)

    async def verify(
        self,
        selector: ObsidianVerifiedUpsertSelector,
    ) -> ObsidianVerifiedUpsertVerification:
        """Diagnose source, identity, index, and duplicate evidence in one read."""
        return await self._readback.verify(selector)

    async def _upsert_serialized(
        self,
        request: ObsidianVerifiedUpsertRequest,
    ) -> ObsidianVerifiedUpsertResult:
        normalized = normalize_verified_upsert_request(request)
        request_hash = verified_upsert_request_hash(normalized)
        checkpoint_key = _CHECKPOINT_PREFIX + normalized.idempotency_key
        store = self._checkpoints.open_store()
        checkpoint = await self._checkpoints.load(
            store=store,
            checkpoint_key=checkpoint_key,
        )
        if checkpoint is not None:
            if checkpoint.request_hash != request_hash:
                raise ObsidianIdempotencyConflictError
            recovered = await self._recovery.recover_checkpoint(
                request=normalized,
                checkpoint=checkpoint,
                store=store,
                checkpoint_key=checkpoint_key,
            )
            if recovered is not None:
                return recovered

        resolution, existing = await self._resolve_active_note(normalized.identity)
        if existing is not None:
            checked = await self._replay_or_require_hash(
                request=normalized,
                request_hash=request_hash,
                resolution=resolution,
                existing=existing,
                store=store,
                checkpoint_key=checkpoint_key,
            )
            if isinstance(checked, ObsidianVerifiedUpsertResult):
                return checked
            existing = checked

        if normalized.supersedes_context_id is not None:
            await self._verify_predecessor(normalized, normalized.supersedes_context_id)
        intent = ObsidianVerifiedUpsertCheckpoint(
            state=ObsidianVerifiedCheckpointState.INTENT_RECORDED,
            request_hash=request_hash,
            logical_identity=normalized.identity,
            canonical_path=resolution.canonical_path,
            title=normalized.title.strip(),
            body_hash=hash_text(normalized.body),
            expected_content_hash=normalized.expected_content_hash,
            target_note_id=None if existing is None else existing.note_id,
        )
        await self._checkpoints.save(
            store=store,
            checkpoint_key=checkpoint_key,
            checkpoint=intent,
        )
        started = replace(
            intent,
            state=ObsidianVerifiedCheckpointState.WRITE_STARTED,
        )
        await self._checkpoints.save(
            store=store,
            checkpoint_key=checkpoint_key,
            checkpoint=started,
        )
        command = build_write_command(
            request=normalized,
            canonical_path=resolution.canonical_path,
            existing=existing,
        )
        try:
            write_result = await self._note_service.write_note(command=command)
        except ObsidianWriteConflictError, ObsidianIdentityConflictError:
            await self._checkpoints.save(
                store=store,
                checkpoint_key=checkpoint_key,
                checkpoint=intent,
            )
            raise
        except (OSError, ObsidianDomainError) as exc:
            return await self._recovery.resolve_write_error(
                request=normalized,
                checkpoint_key=checkpoint_key,
                store=store,
                intent=intent,
                error=exc,
            )

        try:
            await self._commit_projection()
        except Exception as exc:
            return await self._projection_commit_failed(
                request=normalized,
                write_result=write_result,
                intent=intent,
                store=store,
                checkpoint_key=checkpoint_key,
                error=exc,
            )

        readback = await self._readback.verified_post_commit_readback(write_result)
        if readback is None or readback.note_id != write_result.note.note_id:
            unknown = replace(
                intent,
                state=ObsidianVerifiedCheckpointState.UNKNOWN_OUTCOME,
                note_id=write_result.note.note_id,
                warnings=("source_readback_unavailable",),
            )
            await self._checkpoints.save(
                store=store,
                checkpoint_key=checkpoint_key,
                checkpoint=unknown,
            )
            raise ObsidianValidationError(
                "VERIFIED_UPSERT_OUTCOME_UNKNOWN: source readback did not "
                "confirm the canonical note"
            )
        if not verified_request_matches_note(request=normalized, note=readback):
            await self._checkpoints.save_unknown(
                store=store,
                checkpoint_key=checkpoint_key,
                intent=intent,
                note=readback,
                warning="source_readback_drift",
            )
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: canonical source changed before "
                "verified readback",
                current_content_hash=None,
            )

        result = replace(
            self._mapper.from_note(
                request=normalized,
                note=readback,
                operation=self._mapper.operation_from_write_result(
                    write_result.operation
                ),
                warnings=tuple(write_result.warnings),
            ),
            fts_status=self._mapper.projection_status(write_result.fts_status),
            graph_edge_index_status=self._mapper.projection_status(
                write_result.graph_edge_index_status
            ),
            graph_projection_status=self._mapper.projection_status(
                write_result.graph_projection_status
            ),
        )
        await self._checkpoints.save_completed(
            store=store,
            checkpoint_key=checkpoint_key,
            request=normalized,
            request_hash=request_hash,
            note=readback,
            warnings=result.warnings,
        )
        return result

    async def _verify_predecessor(
        self, request: ObsidianVerifiedUpsertRequest, prior_id: str
    ) -> None:
        """Bind a new edition to an authorized, unchanged report in the same family."""
        try:
            prior = await self._note_service.reader.read_note(note_id=prior_id)
        except ObsidianNotFoundError, ObsidianValidationError:
            prior = None
        now = datetime.now(UTC)
        if (
            prior is None
            or not prior.is_shared_source(request.identity.project)
            or not prior.retains_history()
            or request.available_at is None
            or request.available_at > now
            or request.valid_from is None
            or request.valid_from > now
            or not self._canonical_identity_service.matches_edition(
                note=prior, identity=replace(request.identity, edition=None)
            )
            or f"obsidian:{prior_id}#sha256:{prior.source_hash}"
            not in request.provenance["evidence_refs"]
        ):
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: missing or changed source edition",
                current_content_hash=None,
            )

    async def _resolve_active_note(
        self, identity: ObsidianLogicalIdentity
    ) -> tuple[ObsidianCanonicalIdentityResult, ObsidianNote | None]:
        """Resolve one identity to at most one active note, or reject the conflict."""
        resolution = await self._canonical_identity_service.resolve_logical_identity(
            identity
        )
        if resolution.resolution == ObsidianIdentityResolution.AMBIGUOUS:
            raise ObsidianIdentityConflictError(
                operation="verified_upsert",
                requested_note_id=None,
                requested_path=resolution.canonical_path,
                id_target_path=None,
                path_target_id=None,
                recommended_operation="resolve_identity",
            )
        existing = await self._readback.read_existing_for_resolution(resolution)
        if existing is not None and resolution.existing_note_id is None:
            raise ObsidianIdentityConflictError(
                operation="verified_upsert",
                requested_note_id=None,
                requested_path=resolution.canonical_path,
                id_target_path=existing.relative_path,
                path_target_id=existing.note_id,
                recommended_operation="resolve_identity",
            )
        existing_note_id = resolution.existing_note_id
        if existing_note_id is None:
            return resolution, existing
        if existing is None or existing.note_id != existing_note_id:
            active_note = await self._note_service.reader.read_note(
                note_id=existing_note_id
            )
        else:
            active_note = existing
        if not active_note.is_shared_source(identity.project):
            raise ObsidianIdentityConflictError(
                operation="verified_upsert",
                requested_note_id=None,
                requested_path=resolution.canonical_path,
                id_target_path=None,
                path_target_id=None,
                recommended_operation="resolve_identity",
            )
        return resolution, active_note

    async def _replay_or_require_hash(
        self,
        request: ObsidianVerifiedUpsertRequest,
        request_hash: str,
        resolution: ObsidianCanonicalIdentityResult,
        existing: ObsidianNote,
        store: ObsidianCheckpointRunStore,
        checkpoint_key: str,
    ) -> ObsidianVerifiedUpsertResult | ObsidianNote:
        """Return the replay result, or the current note the caller may overwrite."""
        if replaces_context_with_other_type(
            existing=existing, requested_type=request.alexandria_type
        ):
            raise ObsidianIdentityConflictError(
                operation="verified_upsert",
                requested_note_id=existing.note_id,
                requested_path=existing.relative_path,
                id_target_path=existing.relative_path,
                path_target_id=existing.note_id,
                recommended_operation="resolve_identity",
            )
        if verified_request_matches_note(request=request, note=existing):
            refreshed = await self._readback.verify_replay_candidate(
                resolution=resolution,
                existing=existing,
            )
            if refreshed is None:
                raise ObsidianWriteConflictError(
                    "OBSIDIAN_WRITE_CONFLICT: canonical replay source disappeared "
                    "after identity resolution",
                    current_content_hash=None,
                )
            existing = refreshed
            if verified_request_matches_note(request, existing):
                result = self._mapper.from_note(
                    request=request,
                    note=existing,
                    operation=ObsidianVerifiedUpsertOperation.IDEMPOTENT_REPLAY,
                    warnings=("logical_identity_replay",),
                )
                await self._checkpoints.save_completed(
                    store=store,
                    checkpoint_key=checkpoint_key,
                    request=request,
                    request_hash=request_hash,
                    note=existing,
                    warnings=result.warnings,
                )
                return result
        if (
            request.available_at is not None
            or existing.frontmatter.get("available_at") is not None
        ):
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: dated source editions are immutable; "
                "use a distinct identity or edition",
                current_content_hash=None,
            )
        if request.expected_content_hash is None:
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: logical identity already has "
                "different active content; expected_content_hash is required",
                current_content_hash=None,
            )
        if existing.content_hash != request.expected_content_hash:
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: expected content hash does not "
                "match the active logical note",
                current_content_hash=None,
            )
        return existing

    async def _projection_commit_failed(
        self,
        request: ObsidianVerifiedUpsertRequest,
        write_result: ObsidianNoteWriteResult,
        intent: ObsidianVerifiedUpsertCheckpoint,
        store: ObsidianCheckpointRunStore,
        checkpoint_key: str,
        error: Exception,
    ) -> ObsidianVerifiedUpsertResult:
        """Record an unknown outcome: the file may be written, its projection is not."""
        await self._recovery.rollback_projection_safely()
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
