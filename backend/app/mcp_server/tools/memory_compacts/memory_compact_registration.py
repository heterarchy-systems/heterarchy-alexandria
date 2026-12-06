"""Register Memory Compact read, draft edit, review, and promotion MCP tools."""

from __future__ import annotations

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.memory_compacts.memory_compact_tools import (
    alexandria_edit_memory_compact_draft,
    alexandria_get_current_memory_compact,
    alexandria_get_memory_compact,
    alexandria_list_memory_compact_artifacts,
    alexandria_mark_memory_compact_current,
    alexandria_review_memory_compact,
)
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.shared.types.extra_types import JSONValue


def register_memory_compact_tools(
    server: MCPServer, api_client: AlexandriaApiClient
) -> None:
    """Register compact read, semantic draft edit, review, and promotion tools.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by callbacks.
    """

    @server.tool(name="alexandria_get_memory_compact")
    async def _tool_get_memory_compact(
        project: str | None = None,
        compact_id: str | None = None,
        list_artifacts: bool = False,
        status: MemoryCompactStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> JSONValue:
        """Read the CURRENT compact (`compact_id=None`), one compact by id, or list compacts.

        Args:
            project: Optional project scope filter.
            compact_id: Exact Memory Compact identifier when reading one artifact.
            list_artifacts: List paginated compact artifacts instead of a single read.
            status: Optional lifecycle filter when ``list_artifacts=True``.
            limit: Page size when ``list_artifacts=True``.
            offset: Pagination offset when ``list_artifacts=True``.

        Returns:
            Selected or CURRENT Memory Compact payload, or paginated list.
        """
        if list_artifacts:
            return await alexandria_list_memory_compact_artifacts(
                api_client,
                project=project,
                status=status,
                limit=limit,
                offset=offset,
            )
        if compact_id is not None:
            return await alexandria_get_memory_compact(api_client, compact_id)
        return await alexandria_get_current_memory_compact(api_client, project)

    @server.tool(name="alexandria_edit_memory_compact_draft")
    async def _tool_edit_memory_compact_draft(
        compact_id: str, markdown_body: str, expected_draft_hash: str
    ) -> JSONValue:
        """Replace a DRAFT body behind its exact read fence; re-review is mandatory.

        Args:
            compact_id: Canonical draft identity.
            markdown_body: Final semantic body to review.
            expected_draft_hash: Snapshot digest from the previous draft response.

        Returns:
            Updated draft with cleared review and promotion receipt.
        """
        return await alexandria_edit_memory_compact_draft(
            api_client, compact_id, markdown_body, expected_draft_hash
        )

    @server.tool(name="alexandria_review_memory_compact_draft")
    async def _tool_review_memory_compact_draft(compact_id: str) -> JSONValue:
        """Review one Memory Compact draft with the 20/20 quality rubric.

        Args:
            compact_id: Memory Compact identifier.

        Returns:
            Review receipt with item scores and ``review_hash`` fence.
        """
        return await alexandria_review_memory_compact(api_client, compact_id)

    @server.tool(name="alexandria_apply_reviewed_memory_compact")
    async def _tool_apply_reviewed_memory_compact(
        compact_id: str,
        expected_review_hash: str,
    ) -> JSONValue:
        """Promote a reviewed draft behind its review-receipt hash and RAG gates.

        Args:
            compact_id: Memory Compact identifier.
            expected_review_hash: Reviewed-receipt hash from the prior review.

        Returns:
            Promoted CURRENT Memory Compact payload.
        """
        return await alexandria_mark_memory_compact_current(
            api_client,
            compact_id,
            expected_review_hash=expected_review_hash,
        )
