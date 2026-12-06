"""MCP registration for unified graph projection, orphan census, and suggestions."""

from __future__ import annotations

from typing import Literal

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.obsidian.obsidian_orphan_census_backend_gateway import (
    alexandria_acknowledge_graph_orphan,
    alexandria_get_graph_orphan_status,
    alexandria_list_graph_orphans,
    alexandria_suggest_graph_relations,
)
from app.mcp_server.tools.obsidian.vault_maintenance_backend_gateway import (
    alexandria_get_graph_projection_status,
    alexandria_graph_list_issues,
    alexandria_rebuild_graph_projection,
)
from app.shared.types.extra_types import JSONObject, JSONValue

type GraphCareAction = Literal[
    "projection_status",
    "list_issues",
    "rebuild_projection",
    "list_orphans",
    "orphan_status",
    "acknowledge_orphan",
    "suggest_relations",
]
type OrphanDecision = Literal["ACKNOWLEDGED_STANDALONE", "IGNORED_WITH_REASON"]


def register_obsidian_orphan_census_tools(
    server: MCPServer,
    api_client: AlexandriaApiClient,
) -> None:
    """Register the unified graph projection, orphan census, and suggestion tool.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_graph_care")
    async def _tool_graph_care(
        action: GraphCareAction = "projection_status",
        project: str | None = None,
        note_id: str | None = None,
        path: str | None = None,
        code: str | None = None,
        decision: OrphanDecision | None = None,
        reason: str | None = None,
        acknowledged_by: str = "agent",
        limit: int = 50,
        cursor: str | None = None,
    ) -> JSONValue:
        """Inspect or rebuild graph projection, audit link/orphan debt, or suggest relations.

        Args:
            action: Graph care operation to perform.
            project: Optional project filter for ``list_orphans``.
            note_id: Target or source note id for status, issues, acknowledge, or suggest.
            path: Target or source vault path for issues or ``suggest_relations``.
            code: Optional issue code filter for ``list_issues``.
            decision: Orphan disposition for ``acknowledge_orphan``.
            reason: Rationale required when acknowledging ``IGNORED_WITH_REASON``.
            acknowledged_by: Operator or agent identity for ``acknowledge_orphan``.
            limit: Maximum records or suggestions to return.
            cursor: Keyset pagination cursor for ``list_issues`` or ``list_orphans``.

        Returns:
            Graph projection, issue page, orphan census/status, or relation candidates.
        """
        if action == "projection_status":
            return await alexandria_get_graph_projection_status(api_client)
        if action == "rebuild_projection":
            return await alexandria_rebuild_graph_projection(api_client)
        if action == "list_issues":
            return await alexandria_graph_list_issues(
                api_client,
                code=code,
                source_note_id=note_id,
                source_path=path,
                limit=limit,
                cursor=cursor,
            )
        if action == "list_orphans":
            payload: JSONObject = {"limit": limit}
            if project is not None:
                payload["project"] = project
            if cursor is not None:
                payload["cursor"] = cursor
            return await alexandria_list_graph_orphans(api_client, payload)
        if action == "orphan_status":
            if note_id is None:
                raise ValueError("note_id is required for orphan_status")
            return await alexandria_get_graph_orphan_status(
                api_client, {"note_id": note_id}
            )
        if action == "acknowledge_orphan":
            if note_id is None or decision is None:
                raise ValueError(
                    "note_id and decision are required for acknowledge_orphan"
                )
            ack_payload: JSONObject = {
                "note_id": note_id,
                "decision": decision,
                "acknowledged_by": acknowledged_by,
            }
            if reason is not None:
                ack_payload["reason"] = reason
            return await alexandria_acknowledge_graph_orphan(api_client, ack_payload)
        suggest_payload: JSONObject = {"limit": min(max(limit, 1), 50)}
        if note_id is not None:
            suggest_payload["note_id"] = note_id
        if path is not None:
            suggest_payload["path"] = path
        if note_id is None and path is None:
            raise ValueError("note_id or path is required for suggest_relations")
        return await alexandria_suggest_graph_relations(api_client, suggest_payload)
