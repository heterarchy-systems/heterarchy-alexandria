"""Truthful relation result assembly for mutation and projection outcomes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionRebuildReport,
)
from app.obsidian.application.notes.relations.graph_verification import (
    GraphVerificationDTO,
)
from app.obsidian.domain.contracts.obsidian_relation_contracts import (
    ObsidianRelateRequest,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
    ObsidianNoteWriteResult,
)
from app.obsidian.domain.entities.obsidian_relation import (
    ObsidianRelateIssue,
    ObsidianRelateResult,
)
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianWriteOperation
from app.obsidian.domain.event_enum.obsidian_relation_enums import (
    ObsidianRelateCompletionStatus,
)


def degraded_commit_result(
    request: ObsidianRelateRequest,
    source: ObsidianNote,
    target: ObsidianNote,
    write_result: ObsidianNoteWriteResult | None,
    relation_issue: ObsidianRelateIssue,
) -> ObsidianRelateResult:
    """Return source-preserved evidence when request SQL commit is unknown."""
    return ObsidianRelateResult(
        completion_status=ObsidianRelateCompletionStatus.STORED_WITH_PROJECTION_WARNINGS,
        idempotency_key=request.idempotency_key,
        replayed=False,
        source_note_id=source.note_id,
        target_note_id=target.note_id,
        relation=request.relation,
        source_path=source.relative_path,
        target_path=target.relative_path,
        operation=(
            write_result.operation if write_result else ObsidianWriteOperation.UNCHANGED
        ),
        content_hash=source.content_hash,
        storage_status=write_result.storage_status if write_result else "unchanged",
        metadata_status="unknown",
        fts_status="unknown",
        graph_edge_index_status="unknown",
        graph_projection_status="unknown",
        source_link_verified=True,
        target_backlink_verified=False,
        related_notes_verified=False,
        warnings=(relation_issue,),
    )


def build_final_relation_result(
    request: ObsidianRelateRequest,
    replayed: bool,
    source: ObsidianNote,
    target: ObsidianNote,
    write_result: ObsidianNoteWriteResult | None,
    mutation_resolved_after_error: bool,
    final_commit_failed: bool,
    verification: GraphVerificationDTO,
    rebuild_report: ObsidianGraphProjectionRebuildReport | None,
    warnings: Sequence[ObsidianRelateIssue],
) -> ObsidianRelateResult:
    """Assemble the final relation DTO from explicit outcome evidence."""
    if warnings:
        completion = ObsidianRelateCompletionStatus.STORED_WITH_PROJECTION_WARNINGS
    elif replayed:
        completion = ObsidianRelateCompletionStatus.REPLAYED
    else:
        completion = ObsidianRelateCompletionStatus.COMPLETED
    if write_result is not None:
        operation = write_result.operation
        storage_status = write_result.storage_status
        metadata_status = write_result.metadata_status
        fts_status = write_result.fts_status
        edge_index_status = write_result.graph_edge_index_status
    else:
        operation = ObsidianWriteOperation.UNCHANGED
        storage_status = "unchanged"
        metadata_status = fts_status = source.index_status.value
        edge_index_status = "unknown" if verification.edge_id is None else "indexed"
    projection_run_id = verification.projection_run_id
    if projection_run_id is None and rebuild_report is not None:
        projection_run_id = rebuild_report.run_id
    result = ObsidianRelateResult(
        completion_status=completion,
        idempotency_key=request.idempotency_key,
        replayed=replayed,
        source_note_id=source.note_id,
        target_note_id=target.note_id,
        relation=request.relation,
        source_path=source.relative_path,
        target_path=target.relative_path,
        operation=operation,
        content_hash=source.content_hash,
        storage_status=(
            "resolved_after_error" if mutation_resolved_after_error else storage_status
        ),
        metadata_status=metadata_status,
        fts_status=fts_status,
        graph_edge_index_status=edge_index_status,
        graph_projection_status=verification.projection_status,
        source_link_verified=True,
        target_backlink_verified=verification.target_related,
        related_notes_verified=verification.source_related,
        graph_edge_id=verification.edge_id,
        projection_run_id=projection_run_id,
        warnings=tuple(warnings),
    )
    if not final_commit_failed:
        return result
    # The derived rows may have been rolled back, so none of them is evidence.
    return replace(
        result,
        metadata_status="unknown",
        fts_status="unknown",
        graph_edge_index_status="unknown",
        graph_projection_status="unknown",
        target_backlink_verified=False,
        related_notes_verified=False,
        graph_edge_id=None,
        projection_run_id=None,
    )
