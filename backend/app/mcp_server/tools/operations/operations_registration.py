"""Register operational readiness, recovery, and skill-contract MCP tools."""

from __future__ import annotations

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.backend_gateway_policy import DEFAULT_SOURCE_AGENT
from app.mcp_server.tools.obsidian.vault_maintenance_backend_gateway import (
    alexandria_reindex_vault,
)
from app.mcp_server.tools.operations.operations_backend_gateway import (
    alexandria_operational_readiness,
    alexandria_recover,
    alexandria_recovery_run_status,
    alexandria_skill_contract_status,
)
from app.shared.types.extra_types import JSONValue


def register_operations_tools(
    server: MCPServer, api_client: AlexandriaApiClient
) -> None:
    """Register operational readiness, recovery, and skill-contract MCP tools.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_operational_readiness")
    async def _tool_operational_readiness() -> JSONValue:
        """Read operational database, vault, graph, and RAG readiness.

        Returns:
            Backend operational readiness response.
        """
        return await alexandria_operational_readiness(api_client)

    @server.tool(name="alexandria_recover")
    async def _tool_recover(
        dry_run: bool = True,
        trigger: str = "manual",
        actor: str = DEFAULT_SOURCE_AGENT,
        idempotency_key: str | None = None,
        parent_run_id: str | None = None,
        expected_plan_hash: str | None = None,
        run_id: str | None = None,
        reindex_vault: bool = False,
    ) -> JSONValue:
        """Plan/apply recovery, read a persisted `run_id`, or trigger `reindex_vault`.

        Args:
            dry_run: Keep recovery read-only when True; apply planned repairs when False.
            trigger: Recovery plan trigger source.
            actor: Operator or agent requesting the plan.
            idempotency_key: Required when ``dry_run=False``.
            parent_run_id: Optional parent recovery run identifier.
            expected_plan_hash: Required unchanged plan hash when applying.
            run_id: Existing recovery run id to inspect instead of planning/applying.
            reindex_vault: Directly rebuild the Vault metadata index cache when True.

        Returns:
            Recovery plan, executed run, persisted run status, or reindex summary.
        """
        if run_id is not None:
            return await alexandria_recovery_run_status(api_client, run_id)
        if reindex_vault:
            return await alexandria_reindex_vault(api_client)
        return await alexandria_recover(
            api_client,
            dry_run=dry_run,
            trigger=trigger,
            actor=actor,
            idempotency_key=idempotency_key,
            parent_run_id=parent_run_id,
            expected_plan_hash=expected_plan_hash,
        )

    @server.tool(name="alexandria_skill_contract_status")
    async def _tool_skill_contract_status() -> JSONValue:
        """Compare repo skill bundles and Active mirrors with the live runtime toolset.

        Returns:
            Skill contract compatibility report payload.
        """
        return await alexandria_skill_contract_status(api_client)
