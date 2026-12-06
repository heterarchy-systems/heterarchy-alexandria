"""Gateway wrapper for Memory Steward CLI backend calls."""

from __future__ import annotations

from app.cli.type_validate.command_options import (
    MemoryCompactRefreshOptions,
    MemoryStewardReadinessOptions,
)
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.shared.types.extra_types import JSONObject, JSONValue


class _BackendMaintenanceGatewayAdapter:
    """Expose maintenance CLI operations directly over backend steward endpoints."""

    async def alexandria_memory_steward_readiness(
        self,
        client: AlexandriaApiClient,
        project: str | None = None,
        max_compact_age_days: int = 30,
    ) -> JSONValue:
        """Call the Memory Steward readiness backend endpoint.

        Args:
            client: Backend HTTP client.
            project: Optional project filter.
            max_compact_age_days: Maximum acceptable compact age.

        Returns:
            JSON-compatible readiness payload.
        """
        params: JSONObject = {"max_compact_age_days": max_compact_age_days}
        if project is not None:
            params["project"] = project
        return await client.get("/operations/memory-steward/readiness", params=params)

    async def alexandria_memory_steward_refresh_current_compact(
        self,
        client: AlexandriaApiClient,
        project: str | None = None,
        max_compact_age_days: int = 30,
        apply: bool = False,
        force: bool = False,
        covered_to: str | None = None,
    ) -> JSONValue:
        """Call the Memory Steward compact refresh backend endpoint.

        Args:
            client: Backend HTTP client.
            project: Optional project filter.
            max_compact_age_days: Maximum acceptable compact age.
            apply: Whether to create a replacement compact.
            force: Whether to refresh despite fresh readiness.
            covered_to: Optional deterministic coverage end.

        Returns:
            JSON-compatible compact refresh payload.
        """
        payload: JSONObject = {
            "max_compact_age_days": max_compact_age_days,
            "apply": apply,
            "force": force,
        }
        if project is not None:
            payload["project"] = project
        if covered_to is not None:
            payload["covered_to"] = covered_to
        return await client.post(
            "/operations/memory-steward/refresh-current-compact",
            payload,
        )


backend_tool_gateway = _BackendMaintenanceGatewayAdapter()


class MaintenanceGateway:
    """Call maintenance backend functions with shared client state."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize MaintenanceGateway state and dependencies.

        Args:
            client: Shared backend API client.
        """
        self._client = client

    async def readiness(self, options: MemoryStewardReadinessOptions) -> JSONValue:
        """Return Memory Steward readiness for the configured project scope.

        Args:
            options: Readiness command options.

        Returns:
            JSON-compatible readiness payload.
        """
        return await backend_tool_gateway.alexandria_memory_steward_readiness(
            self._client,
            project=options.project,
            max_compact_age_days=options.max_compact_age_days,
        )

    async def refresh_current_compact(
        self, options: MemoryCompactRefreshOptions
    ) -> JSONValue:
        """Plan or apply a CURRENT Memory Compact refresh.

        Args:
            options: Compact refresh command options.

        Returns:
            JSON-compatible compact refresh payload.
        """
        return await backend_tool_gateway.alexandria_memory_steward_refresh_current_compact(
            self._client,
            project=options.project,
            max_compact_age_days=options.max_compact_age_days,
            apply=options.apply,
            force=options.force,
            covered_to=options.covered_to,
        )
