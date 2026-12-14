"""Read-only graph issue listing backed by the deterministic compute authority."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionStatusReport,
)
from app.obsidian.application.graph.projection.obsidian_graph_projection_source_builder import (
    build_graph_issue_details,
)
from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
    ObsidianGraphIssueListQuery,
    ObsidianGraphIssueListResult,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    IObsidianGraphProjectionSourceRepository,
)


class ObsidianGraphIssueListService:
    """List graph projection issues with exact source and target detail.

    When wired with the published graph projection reader, listings serve the
    already-computed issue detail snapshot directly in memory. When no reader is
    wired, listings recompute from the current index state through the same
    deterministic compute authority.
    """

    def __init__(
        self,
        source: IObsidianGraphProjectionSourceRepository,
        compute_provider: IObsidianGraphProjectionComputeProvider,
        projection_status: Callable[[], Awaitable[ObsidianGraphProjectionStatusReport]],
        batch_size: int = 500,
        reader: IObsidianGraphProjectionReader | None = None,
    ) -> None:
        """Create the graph issue list service.

        Args:
            source: Read-only typed projection source rows.
            compute_provider: Deterministic projection compute authority.
            projection_status: Active projection status reader for run ids.
            batch_size: Maximum nodes and edges included in one compute batch.
            reader: Optional published projection reader caching issue details.

        Raises:
            ValueError: When the requested batch size is not positive.
        """
        if batch_size <= 0:
            raise ValueError("batch_size must be greater than zero")
        self._source = source
        self._compute_provider = compute_provider
        self._projection_status = projection_status
        self._batch_size = batch_size
        self._reader = reader

    async def list_issues(
        self,
        query: ObsidianGraphIssueListQuery,
    ) -> ObsidianGraphIssueListResult:
        """List issues for the active projection or current index state.

        Args:
            query: Bounded filter and pagination query.

        Returns:
            One bounded page of issue detail in edge-id order.
        """
        if self._reader is not None:
            run_id, details = await self._reader.issue_details()
        else:
            notes = await self._source.list_projection_notes()
            edges = await self._source.list_projection_edges()
            snapshot = self._compute_provider.compute(notes, edges, self._batch_size)
            run_id = await self._active_run_id()
            details = build_graph_issue_details(
                snapshot.issues,
                notes,
                edges,
                projection_run_id=run_id,
            )
        return _paginate_issues(details, query=query, run_id=run_id)

    async def _active_run_id(self) -> str | None:
        """Return the active projection run id without failing the listing.

        Returns:
            Active projection run id, or None when unavailable.
        """
        try:
            status: ObsidianGraphProjectionStatusReport = (
                await self._projection_status()
            )
        except OSError, ValueError:
            return None
        return status.run_id


def _paginate_issues(
    details: tuple[ObsidianGraphIssueDetail, ...],
    *,
    query: ObsidianGraphIssueListQuery,
    run_id: str | None,
) -> ObsidianGraphIssueListResult:
    """Apply filter and keyset pagination over edge-id-sorted issue details.

    Args:
        details: Sorted edge-level diagnostic details.
        query: Bounded filter and cursor query.
        run_id: Active projection run identifier.

    Returns:
        Bounded page of matching issue details and next keyset cursor.
    """
    filtered = [
        item
        for item in details
        if (query.code is None or item.code == query.code)
        and (
            query.source_note_id is None or item.source_note_id == query.source_note_id
        )
        and (query.source_path is None or item.source_path == query.source_path)
    ]
    if query.cursor is not None:
        filtered = [item for item in filtered if item.edge_id > query.cursor]
    page = filtered[: query.limit]
    next_cursor = page[-1].edge_id if len(filtered) > query.limit else None
    return ObsidianGraphIssueListResult(
        issues=tuple(page),
        next_cursor=next_cursor,
        run_id=run_id,
    )
