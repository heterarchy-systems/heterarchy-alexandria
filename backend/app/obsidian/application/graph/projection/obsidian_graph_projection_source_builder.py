"""Build graph projection snapshots from the Obsidian index through explicit compute authority."""

from __future__ import annotations

from dataclasses import replace

from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionSourceBuilderProtocol,
)
from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjectionIssue,
    ObsidianGraphProjectionSourceSnapshot,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    IObsidianGraphProjectionSourceRepository,
    ObsidianGraphProjectionSourceEdge,
    ObsidianGraphProjectionSourceNote,
)
from app.shared.compute.native_text_hashing import hash_texts
from app.shared.infrastructure.critical_task import run_critical_sync


class ObsidianGraphProjectionSourceBuilder(
    ObsidianGraphProjectionSourceBuilderProtocol
):
    """Load typed graph source rows and delegate deterministic compute authority."""

    def __init__(
        self,
        source: IObsidianGraphProjectionSourceRepository,
        compute_provider: IObsidianGraphProjectionComputeProvider,
        batch_size: int = 500,
    ) -> None:
        """Create the projection source builder.

        Args:
            source: Read-only typed projection source.
            compute_provider: Explicit deterministic projection compute authority.
            batch_size: Maximum nodes and edges included in each batch.

        Raises:
            ValueError: When the requested batch size is not positive.
        """
        if batch_size <= 0:
            raise ValueError("batch_size must be greater than zero")
        self._source = source
        self._batch_size = batch_size
        self._compute_provider = compute_provider

    async def build(self) -> ObsidianGraphProjectionSourceSnapshot:
        """Load the current index state and return its computed projection snapshot.

        Returns:
            Immutable projection, explicit source issues, and edge issue details.
        """
        notes = await self._source.list_projection_notes()
        edges = await self._source.list_projection_edges()
        compute_provider = self._compute_provider
        batch_size = self._batch_size

        def compute_projection() -> ObsidianGraphProjectionSourceSnapshot:
            """Compute projection snapshot and broken-edge issue details off-loop.

            Returns:
                Computed projection snapshot enriched with issue details.
            """
            computed = compute_provider.compute(notes, edges, batch_size)
            if computed.issue_details or not computed.issues:
                return computed
            details = build_graph_issue_details(computed.issues, notes, edges)
            if not details:
                return computed
            return replace(computed, issue_details=details)

        # Source rows are per-call values; the async source/session stays in this task.
        return await run_critical_sync(compute_projection)


def build_graph_issue_details(
    issues: tuple[ObsidianGraphProjectionIssue, ...],
    notes: tuple[ObsidianGraphProjectionSourceNote, ...],
    edges: tuple[ObsidianGraphProjectionSourceEdge, ...],
    *,
    projection_run_id: str | None = None,
) -> tuple[ObsidianGraphIssueDetail, ...]:
    """Build sorted edge-level diagnostic details from computed projection issues.

    Args:
        issues: Non-fatal issues emitted by deterministic graph compute.
        notes: Source notes keyed by note identity for source title resolution.
        edges: Source edges keyed by edge identity for broken-link detail.
        projection_run_id: Optional active projection run identifier.

    Returns:
        Sorted immutable issue details in ascending edge-id order.
    """
    if not any(issue.edge_id is not None for issue in issues):
        return ()
    edge_by_id = {edge["edge_id"]: edge for edge in edges}
    title_by_id = {note["note_id"]: note["title"] for note in notes}
    matched: list[
        tuple[ObsidianGraphProjectionIssue, ObsidianGraphProjectionSourceEdge]
    ] = []
    for issue in issues:
        if issue.edge_id is None:
            continue
        edge = edge_by_id.get(issue.edge_id)
        if edge is not None:
            matched.append((issue, edge))
    if not matched:
        return ()
    issue_ids = hash_texts(
        tuple(f"{issue.code.value}\x1f{issue.edge_id}" for issue, _ in matched)
    )
    details = [
        ObsidianGraphIssueDetail(
            issue_id=issue_id,
            code=issue.code.value,
            edge_id=edge["edge_id"],
            source_note_id=edge["source_note_id"],
            source_path=edge["source_path"],
            source_title=title_by_id.get(edge["source_note_id"]),
            target_path=edge["target_path"],
            relation=edge["relation"],
            detail=issue.detail,
            projection_run_id=projection_run_id,
        )
        for (issue, edge), issue_id in zip(matched, issue_ids, strict=True)
    ]
    details.sort(key=lambda item: item.edge_id)
    return tuple(details)
