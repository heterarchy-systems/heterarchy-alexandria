"""Register focused Memory Steward readiness and compaction MCP tools."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.memory_compacts.memory_steward_diagnose_tools import (
    alexandria_memory_steward_diagnose,
    alexandria_memory_steward_seal,
)
from app.mcp_server.tools.memory_compacts.memory_steward_readiness_tools import (
    alexandria_memory_steward_readiness,
    alexandria_memory_steward_refresh_current_compact,
)
from app.shared.types.extra_types import JSONValue

type StewardReadinessMode = Literal["compact", "diagnose", "seal"]


def register_memory_steward_tools(
    server: MCPServer,
    api_client: AlexandriaApiClient,
) -> None:
    """Register Memory Steward operational tools.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_memory_steward_readiness")
    async def _tool_memory_steward_readiness(
        mode: StewardReadinessMode = "compact",
        project: str | None = None,
        max_compact_age_days: int = 30,
    ) -> JSONValue:
        """Run Steward compact readiness (`compact`), full `diagnose`, or final `seal`.

        Args:
            mode: Steward inspection mode (``compact``, ``diagnose``, or ``seal``).
            project: Optional project scope filter for ``compact`` mode.
            max_compact_age_days: Maximum acceptable compact age in days.

        Returns:
            Steward readiness, diagnostic composition, or circulation seal verdict.
        """
        if mode == "diagnose":
            return await alexandria_memory_steward_diagnose(api_client)
        if mode == "seal":
            return await alexandria_memory_steward_seal(api_client)
        return await alexandria_memory_steward_readiness(
            api_client,
            project=project,
            max_compact_age_days=max_compact_age_days,
        )

    @server.tool(name="alexandria_memory_steward_refresh_current_compact")
    async def _tool_memory_steward_refresh_current_compact(
        project: str | None = None,
        max_compact_age_days: int = 30,
        apply: bool = False,
        force: bool = False,
        covered_to: str | None = None,
        draft_only: bool = False,
        source_refs: Sequence[Mapping[str, JSONValue]] | None = None,
        semantic_template: Mapping[str, str] | str | None = None,
        final_markdown: str | None = None,
    ) -> JSONValue:
        """Plan or apply a CURRENT or DRAFT Memory Compact refresh from readiness evidence.

        Args:
            project: Optional project scope filter for the compact.
            max_compact_age_days: Maximum acceptable age in days for the current compact.
            apply: Persist the generated compact when refresh is needed.
            force: Refresh even when the current compact is already fresh.
            covered_to: Optional ISO-8601 coverage end timestamp.
            draft_only: Create a DRAFT for semantic editing instead of CURRENT.
            source_refs: Optional project-specific source references.
            semantic_template: Optional project-specific section content.
            final_markdown: Optional final agent-edited Markdown body.

        Returns:
            Refresh plan, optional creation result, and post-refresh readiness summary.
        """
        return await alexandria_memory_steward_refresh_current_compact(
            api_client,
            project=project,
            max_compact_age_days=max_compact_age_days,
            apply=apply,
            force=force,
            covered_to=covered_to,
            draft_only=draft_only,
            source_refs=source_refs,
            semantic_template=semantic_template,
            final_markdown=final_markdown,
        )
