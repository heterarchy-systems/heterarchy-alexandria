"""Read-only graph issue listing backed by the deterministic compute authority."""

from __future__ import annotations

from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
    ObsidianGraphIssueListQuery,
    ObsidianGraphIssueListResult,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)


class ObsidianGraphIssueListService:
    """List graph projection issues from the published PostgreSQL projection reader."""

    def __init__(self, reader: IObsidianGraphProjectionReader) -> None:
        """Create the graph issue list service."""
        self._reader = reader

    async def list_issues(
        self,
        query: ObsidianGraphIssueListQuery,
    ) -> ObsidianGraphIssueListResult:
        """List issues for the active projection snapshot."""
        run_id, details = await self._reader.issue_details()
        return _paginate_issues(details, query=query, run_id=run_id)


def _paginate_issues(
    details: tuple[ObsidianGraphIssueDetail, ...],
    *,
    query: ObsidianGraphIssueListQuery,
    run_id: str | None,
) -> ObsidianGraphIssueListResult:
    """Apply filter and keyset pagination over edge-id-sorted issue details."""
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
