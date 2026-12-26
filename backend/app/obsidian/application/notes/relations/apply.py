"""Apply one durable relation operation under the shared index lease."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace

from app.obsidian.application.graph.obsidian_graph_service import ObsidianGraphService
from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionRebuildService,
)
from app.obsidian.application.notes.relations.checkpoints import (
    load_checkpoint,
    save_checkpoint,
)
from app.obsidian.application.notes.relations.contracts import (
    issue,
    validate_source_hash,
)
from app.obsidian.application.notes.relations.graph_verification import (
    GraphVerifier,
)
from app.obsidian.application.notes.relations.mapping import (
    build_final_relation_result,
    degraded_commit_result,
)
from app.obsidian.application.notes.relations.obsidian_relation_mutation_service import (
    ExpectedSourceHash,
    ForceUnchecked,
    ObsidianRelationMutationService,
    relation_present,
)
from app.obsidian.application.notes.relations.relation_enums import (
    RelationIssueCapability,
    RelationIssueCode,
)
from app.obsidian.application.service.notes.obsidian_note_service import (
    ObsidianNoteService,
)
from app.obsidian.domain.contracts.obsidian_relation_contracts import (
    ObsidianRelateRequest,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
    ObsidianNoteWriteResult,
)
from app.obsidian.domain.entities.obsidian_relation import (
    ObsidianRelateCheckpoint,
    ObsidianRelateIssue,
    ObsidianRelateResult,
)
from app.obsidian.domain.event_enum.obsidian_relation_enums import (
    ObsidianRelateCompletionStatus,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.obsidian.infrastructure.obsidian_checkpoint_run_store import (
    ObsidianCheckpointRunStore,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianDomainError,
    ObsidianIdempotencyConflictError,
    ObsidianNotFoundError,
    ObsidianWriteConflictError,
)
from app.shared.exceptions.obsidian_relation_exceptions import (
    ObsidianRelateTargetNotFoundError,
)


class RelationApplyCoordinator:
    """Own the serialized canonical and graph relation application loop."""

    def __init__(
        self,
        *,
        note_service: ObsidianNoteService,
        graph_projection_rebuild_service: ObsidianGraphProjectionRebuildService,
        graph_service: ObsidianGraphService,
        graph_reader: IObsidianGraphProjectionReader,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
        commit_projection: Callable[[], Awaitable[None]],
        rollback_projection: Callable[[], Awaitable[None]],
    ) -> None:
        """Create one relation loop over existing note, graph and index owners.

        Args:
            note_service: Canonical note mutation owner and source reader.
            graph_service: Existing directed relation read owner.
            index_maintenance_coordinator: Shared operation serialization owner.
        """
        self._note_service = note_service
        self._graph_projection_rebuild_service = graph_projection_rebuild_service
        self._index_maintenance_coordinator = index_maintenance_coordinator
        self._commit_projection = commit_projection
        self._rollback_projection = rollback_projection
        self._relation_mutation = ObsidianRelationMutationService(
            note_service=note_service
        )
        self._graph_verifier = GraphVerifier(
            graph_service=graph_service,
            graph_reader=graph_reader,
        )

    async def apply(
        self,
        request: ObsidianRelateRequest,
        request_hash: str,
        checkpoint_key: str,
        store: ObsidianCheckpointRunStore,
    ) -> ObsidianRelateResult:
        """Apply a normalized, validated request within its one shared lease.

        Args:
            request_hash: Stable hash of the closed request identity.
            store: One invocation-owned relation checkpoint store.
        """
        async with self._index_maintenance_coordinator.operation(
            "obsidian_relate",
            wait=True,
        ):
            checkpoint = await load_checkpoint(store, checkpoint_key)
            if checkpoint is not None and checkpoint.request_hash != request_hash:
                raise ObsidianIdempotencyConflictError
            source = await self._note_service.reader.read_note(
                note_id=request.source_note_id
            )
            target = await self._read_target(request.target_note_id)
            if checkpoint is None:
                validate_source_hash(request, source.content_hash)
            if (
                checkpoint is not None
                and source.content_hash != checkpoint.source_content_hash
            ):
                raise ObsidianWriteConflictError(
                    "OBSIDIAN_WRITE_CONFLICT: relation checkpoint source content hash "
                    "drifted before replay",
                    current_content_hash=None,
                )

            linked = relation_present(source, target, request.relation)
            write_result: ObsidianNoteWriteResult | None = None
            mutation_resolved_after_error = False
            if checkpoint is not None:
                if not linked:
                    raise ObsidianWriteConflictError(
                        "OBSIDIAN_WRITE_CONFLICT: recorded source relationship is "
                        "absent; durable recovery is required before another mutation",
                        current_content_hash=None,
                    )
                replay = await self._verified_replay(checkpoint, source, target)
                if replay is not None:
                    await save_checkpoint(
                        store, checkpoint_key, replace(checkpoint, result=replay)
                    )
                    return replay
            elif not linked:
                source, write_result = await self._write_relation(
                    request, source, target
                )
                mutation_resolved_after_error = write_result is None

            try:
                await self._commit_projection()
            except Exception as exc:
                await self._rollback_after_projection_failure()
                source_after = await self._note_service.reader.read_note(
                    note_id=request.source_note_id
                )
                if not relation_present(source_after, target, request.relation):
                    raise
                degraded = degraded_commit_result(
                    request=request,
                    source=source_after,
                    target=target,
                    write_result=write_result,
                    relation_issue=issue(
                        code=RelationIssueCode.PROJECTION_COMMIT_FAILED,
                        cause=f"{type(exc).__name__}: {exc}",
                        affected_capability=RelationIssueCapability.METADATA_AND_EDGE_INDEX,
                        safe_next_action="replay the same idempotency key after database readiness recovers",
                        recovery_run_id=None,
                    ),
                )
                await save_checkpoint(
                    store,
                    checkpoint_key,
                    ObsidianRelateCheckpoint(
                        request_hash=request_hash,
                        source_note_id=source_after.note_id,
                        target_note_id=target.note_id,
                        relation=request.relation,
                        source_content_hash=source_after.content_hash,
                        result=degraded,
                    ),
                )
                return degraded

            warnings: list[ObsidianRelateIssue] = []
            if mutation_resolved_after_error:
                warnings.append(
                    issue(
                        code=RelationIssueCode.MUTATION_OUTCOME_RESOLVED,
                        cause="the canonical write raised before its durable outcome was known",
                        affected_capability=RelationIssueCapability.CANONICAL_RELATION_WRITE,
                        safe_next_action="read the source relation and replay the same idempotency key",
                        recovery_run_id=None,
                    )
                )

            rebuild_report = None
            try:
                rebuild_report = await self._graph_projection_rebuild_service.rebuild(
                    operation_name="graph_projection_rebuild:note_relate",
                )
            except Exception as exc:
                warnings.append(
                    issue(
                        code=RelationIssueCode.GRAPH_PROJECTION_REBUILD_FAILED,
                        cause=f"{type(exc).__name__}: {exc}",
                        affected_capability=RelationIssueCapability.GRAPH_PROJECTION,
                        safe_next_action="retry the same idempotency key after graph readiness recovers",
                        recovery_run_id=None,
                    )
                )

            final_commit_failed = False
            try:
                await self._commit_projection()
            except Exception as exc:
                final_commit_failed = True
                await self._rollback_after_projection_failure()
                warnings.append(
                    issue(
                        code=RelationIssueCode.DERIVED_INDEX_COMMIT_FAILED,
                        cause=f"{type(exc).__name__}: {exc}",
                        affected_capability=RelationIssueCapability.METADATA_AND_EDGE_INDEX,
                        safe_next_action="replay the same idempotency key after database readiness recovers",
                        recovery_run_id=None,
                    )
                )
                try:
                    source = await self._note_service.reader.read_note(
                        note_id=request.source_note_id
                    )
                except (OSError, ObsidianDomainError) as readback_exc:
                    warnings.append(
                        issue(
                            code=RelationIssueCode.DERIVED_INDEX_READBACK_FAILED,
                            cause=f"{type(readback_exc).__name__}: {readback_exc}",
                            affected_capability=RelationIssueCapability.METADATA_AND_EDGE_INDEX,
                            safe_next_action="replay the same idempotency key after source read readiness recovers",
                            recovery_run_id=None,
                        )
                    )

            verification = await self._graph_verifier.verify(
                source_note_id=source.note_id,
                target_note_id=target.note_id,
                relation=request.relation,
            )
            warnings.extend(verification.warnings)
            if rebuild_report is not None and rebuild_report.status == "failed":
                warnings.append(
                    issue(
                        code=RelationIssueCode.GRAPH_PROJECTION_REBUILD_FAILED,
                        cause="the graph projection rebuild did not activate a new snapshot",
                        affected_capability=RelationIssueCapability.GRAPH_PROJECTION,
                        safe_next_action="retry the same idempotency key after graph readiness recovers",
                        recovery_run_id=rebuild_report.run_id,
                    )
                )
            if rebuild_report is not None and rebuild_report.issue_total > 0:
                warnings.append(
                    issue(
                        code=RelationIssueCode.GRAPH_PROJECTION_SOURCE_ISSUES,
                        cause=(
                            f"{rebuild_report.issue_total} non-fatal source issue(s) "
                            "were reported during graph projection rebuild"
                        ),
                        affected_capability=RelationIssueCapability.GRAPH_PROJECTION,
                        safe_next_action="inspect graph diagnostics; the requested edge remains independently verified",
                        recovery_run_id=rebuild_report.run_id,
                    )
                )

            result = build_final_relation_result(
                request=request,
                replayed=checkpoint is not None,
                source=source,
                target=target,
                write_result=write_result,
                mutation_resolved_after_error=mutation_resolved_after_error,
                final_commit_failed=final_commit_failed,
                verification=verification,
                rebuild_report=rebuild_report,
                warnings=warnings,
            )
            checkpoint = ObsidianRelateCheckpoint(
                request_hash=request_hash,
                source_note_id=source.note_id,
                target_note_id=target.note_id,
                relation=request.relation,
                source_content_hash=source.content_hash,
                result=result,
            )
            await save_checkpoint(store, checkpoint_key, checkpoint)
            return result

    async def _verified_replay(
        self,
        checkpoint: ObsidianRelateCheckpoint,
        source: ObsidianNote,
        target: ObsidianNote,
    ) -> ObsidianRelateResult | None:
        """Return the recorded outcome only while its graph evidence still holds."""
        verification = await self._graph_verifier.verify(
            source_note_id=source.note_id,
            target_note_id=target.note_id,
            relation=checkpoint.relation,
        )
        if (
            checkpoint.result.completion_status
            not in {
                ObsidianRelateCompletionStatus.COMPLETED,
                ObsidianRelateCompletionStatus.REPLAYED,
            }
            or verification.warnings
            or not verification.source_related
            or not verification.target_related
            or verification.edge_id is None
        ):
            return None
        return replace(
            checkpoint.result,
            completion_status=ObsidianRelateCompletionStatus.REPLAYED,
            replayed=True,
            source_path=source.relative_path,
            target_path=target.relative_path,
            content_hash=source.content_hash,
            graph_edge_id=verification.edge_id,
            projection_run_id=verification.projection_run_id,
            graph_projection_status=verification.projection_status,
            source_link_verified=True,
            target_backlink_verified=True,
            related_notes_verified=True,
        )

    async def _write_relation(
        self,
        request: ObsidianRelateRequest,
        source: ObsidianNote,
        target: ObsidianNote,
    ) -> tuple[ObsidianNote, ObsidianNoteWriteResult | None]:
        """Write the link and read it back.

        The write result is None when the write raised but the link is durable.
        """
        try:
            write_result = await self._relation_mutation.relate(
                source=source,
                target=target,
                relation=request.relation,
                cas_fence=(
                    ForceUnchecked()
                    if request.expected_source_hash is None
                    else ExpectedSourceHash(sha256=request.expected_source_hash)
                ),
            )
        except Exception:
            try:
                source_after = await self._note_service.reader.read_note(
                    note_id=request.source_note_id
                )
                validate_source_hash(request, source_after.content_hash)
            except Exception:
                await self._rollback_after_projection_failure()
                raise
            if not relation_present(source_after, target, request.relation):
                await self._rollback_after_projection_failure()
                raise
            return source_after, None
        source_after = await self._note_service.reader.read_note(
            note_id=request.source_note_id
        )
        if not relation_present(source_after, target, request.relation):
            await self._rollback_after_projection_failure()
            raise ObsidianDomainError(
                "RELATE_READBACK_FAILED: source relation was not persisted"
            )
        return source_after, write_result

    async def _rollback_after_projection_failure(self) -> None:
        """Preserve the original failure when transaction rollback also fails."""
        try:
            await self._rollback_projection()
        except Exception:
            return

    async def _read_target(self, target_note_id: str) -> ObsidianNote:
        """Read the exact target and reject implicit target creation."""
        try:
            return await self._note_service.reader.read_note(note_id=target_note_id)
        except ObsidianNotFoundError as exc:
            raise ObsidianRelateTargetNotFoundError(target_note_id) from exc
