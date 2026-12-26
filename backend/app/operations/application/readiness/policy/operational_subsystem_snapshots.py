"""Subsystem snapshot mappers for operational readiness probing."""

from __future__ import annotations

from app.memory.domain.entities.context_read_models import RagDependencyHealth
from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionStatusReport,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianVaultStatus
from app.operations.domain.entities.operational_readiness import (
    OperationalGraphSnapshot,
    OperationalRagSnapshot,
    OperationalVaultSnapshot,
)
from app.operations.domain.event_enum.operational_readiness_enums import (
    OperationalGraphProjectionStatus,
    OperationalReadinessNextAction as _NextAction,
    OperationalReadinessWarningCode as _WarnCode,
)


def vault_snapshot(status: ObsidianVaultStatus) -> OperationalVaultSnapshot:
    """Project an Obsidian vault status into an operational readiness snapshot."""
    return OperationalVaultSnapshot(
        exists=status.vault_exists,
        readable=status.vault_exists and status.alexandria_root_exists,
        vault_path=status.vault_path,
        alexandria_root=status.alexandria_root,
        alexandria_root_exists=status.alexandria_root_exists,
        indexed_notes=status.indexed_notes,
        stale_notes=status.stale_notes,
        error_notes=status.error_notes,
    )


def graph_snapshot_from_status(
    status: ObsidianGraphProjectionStatusReport | None,
) -> OperationalGraphSnapshot:
    """Map an existing graph status report without asserting freshness.

    Args:
        status: Persisted graph projection status report, or None if unchecked.
    """
    if status is None:
        return OperationalGraphSnapshot(
            status=OperationalGraphProjectionStatus.UNKNOWN.value,
            enabled=False,
            node_count=None,
            edge_count=None,
            run_id=None,
            projection_revision=None,
            warnings=(_WarnCode.GRAPH_PROJECTION_UNCHECKED.value,),
            recommended_operation=None,
        )
    return OperationalGraphSnapshot(
        status=str(status.status),
        enabled=status.enabled,
        node_count=status.node_count,
        edge_count=status.edge_count,
        run_id=status.run_id,
        projection_revision=(
            None
            if status.projection_version is None
            else str(status.projection_version)
        ),
        warnings=(
            (_WarnCode.GRAPH_PROJECTION_STATUS_ERROR.value,) if status.errors else ()
        ),
        recommended_operation=(
            _NextAction.ALEXANDRIA_GRAPH_LIST_ISSUES.value
            if status.last_run_issue_total > 0
            else None
        ),
        last_run_issue_total=status.last_run_issue_total,
    )


def rag_snapshot(health: RagDependencyHealth) -> OperationalRagSnapshot:
    """Project RAG dependency health into an operational readiness snapshot."""
    return OperationalRagSnapshot(
        fts=health.fts,
        vector=health.vector,
        embedding=health.embedding,
        effective_strategy=health.default_strategy,
        model_name=health.model_name,
        dimensions=health.dimensions,
        fingerprint=health.fingerprint,
        source_statuses=tuple(health.source_statuses),
        warnings=tuple(health.warnings),
    )
