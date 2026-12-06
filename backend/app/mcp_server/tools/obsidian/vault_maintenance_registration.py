"""Register focused vault temporal coverage and move MCP tools."""

from __future__ import annotations

from collections.abc import Sequence

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.obsidian.vault_maintenance_backend_gateway import (
    alexandria_temporal_coverage,
    alexandria_vault_apply_moves,
    alexandria_vault_move_plan,
)
from app.shared.types.extra_types import JSONObject, JSONValue


def register_vault_maintenance_tools(
    server: MCPServer,
    api_client: AlexandriaApiClient,
) -> None:
    """Register deterministic temporal coverage and safe vault move tools.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_temporal_coverage")
    async def _tool_temporal_coverage(
        project: str,
        start_date: str,
        end_date: str,
        families: Sequence[str] | None = None,
        not_expected: Sequence[dict[str, str]] | None = None,
        timezone: str = "Asia/Seoul",
    ) -> JSONValue:
        """Classify per-date report-family packet coverage deterministically.

        Args:
            project: Project identity whose packets are evaluated.
            start_date: Inclusive ISO range start.
            end_date: Inclusive ISO range end.
            families: Expected report families; empty reports observed families only.
            not_expected: Explicit ``{"family", "date"}`` calendar exclusions.
            timezone: IANA timezone for open-day and week boundaries.

        Returns:
            Deterministic coverage matrix payload.
        """
        payload: JSONObject = {
            "project": project,
            "start_date": start_date,
            "end_date": end_date,
            "timezone": timezone,
        }
        if families:
            payload["families"] = list(families)
        if not_expected:
            payload["not_expected"] = [dict(entry) for entry in not_expected]
        result = await alexandria_temporal_coverage(api_client, payload)
        return result.model_dump(mode="json")

    @server.tool(name="alexandria_vault_move_plan")
    async def _tool_vault_move_plan(
        moves: list[dict[str, str]],
        apply: bool = False,
    ) -> JSONValue:
        """Preview (`apply=False`) or execute (`apply=True`) safe vault note moves.

        Args:
            moves: Source-to-destination vault path move specifications.
            apply: Execute moves and link rewrites when True; dry-run plan when False.

        Returns:
            Move plan or applied move receipt detailing link rewrites and checks.
        """
        if apply:
            return await alexandria_vault_apply_moves(api_client, moves)
        return await alexandria_vault_move_plan(api_client, moves)
