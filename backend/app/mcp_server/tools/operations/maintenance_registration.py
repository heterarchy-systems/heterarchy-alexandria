"""MCPServer registration for queued maintenance and DLQ operations."""

from __future__ import annotations

from typing import Literal

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.operations.maintenance_backend_gateway import (
    alexandria_get_maintenance_jobs,
    alexandria_get_maintenance_queue_status,
    alexandria_list_maintenance_dead_letters,
    alexandria_maintenance_dlq_inspect,
    alexandria_maintenance_dlq_reconcile,
    alexandria_maintenance_dlq_retire,
    alexandria_maintenance_dlq_retry,
    alexandria_reindex_context_embeddings,
)
from app.shared.types.extra_types import JSONValue

type MaintenanceQueueAction = Literal[
    "queue_status",
    "jobs",
    "dlq_list",
    "dlq_inspect",
    "dlq_reconcile",
    "dlq_retry",
    "dlq_retire",
]


def register_maintenance_tools(
    server: MCPServer,
    api_client: AlexandriaApiClient,
) -> None:
    """Register embedding reindex submission and unified queue/DLQ tools.

    Args:
        server: MCP server receiving the maintenance tool registrations.
        api_client: Backend API client shared by the registered tool closures.
    """

    @server.tool(name="alexandria_reindex_context_embeddings")
    async def reindex_context_embeddings_tool(
        requested_by: str = "mcp",
        source_id: str = "manual",
        limit: int = 250,
        force: bool = False,
    ) -> JSONValue:
        """Queue a bounded embedding reindex; poll via `alexandria_maintenance_queue`.

        Args:
            requested_by: Operator or automation identity recorded on the job.
            source_id: Stable source identifier used for duplicate suppression.
            limit: Maximum number of Context chunks to process.
            force: Whether matching embeddings should be rebuilt.

        Returns:
            Queued maintenance job payload returned by the backend.
        """
        return await alexandria_reindex_context_embeddings(
            api_client,
            requested_by,
            source_id,
            limit,
            force,
        )

    @server.tool(name="alexandria_maintenance_queue")
    async def maintenance_queue_tool(
        action: MaintenanceQueueAction = "queue_status",
        job_ids: list[str] | None = None,
        entry_id: str | None = None,
        limit: int = 50,
        dry_run: bool = True,
        reason: str = "operator inspection",
        classification: str | None = None,
        retired_by: str = "mcp",
    ) -> JSONValue:
        """Inspect queue status, poll up to 50 `job_ids`, or inspect/reconcile/retry/retire DLQ.

        Args:
            action: Queue or DLQ operation to run.
            job_ids: One to fifty maintenance job IDs when ``action="jobs"``.
            entry_id: Dead-letter entry id for ``dlq_inspect``/``reconcile``/``retry``/``retire``.
            limit: Maximum DLQ entries returned when ``action="dlq_list"``.
            dry_run: Preview retry eligibility without mutating when ``action="dlq_retry"``.
            reason: Operator rationale for ``dlq_retry`` or ``dlq_retire``.
            classification: Retirement classification required for ``dlq_retire``.
            retired_by: Actor recorded when ``action="dlq_retire"``.

        Returns:
            Queue snapshot, job lifecycle states, or DLQ inspection/mutation receipt.
        """
        if action == "queue_status":
            return await alexandria_get_maintenance_queue_status(api_client)
        if action == "jobs":
            if not job_ids or len(job_ids) > 50:
                raise ValueError("job_ids must contain 1..50 IDs")
            response = await alexandria_get_maintenance_jobs(api_client, job_ids)
            return response.model_dump(mode="json")
        if action == "dlq_list":
            return await alexandria_list_maintenance_dead_letters(api_client, limit)
        if entry_id is None:
            raise ValueError(f"entry_id is required when action={action!r}")
        if action == "dlq_inspect":
            return await alexandria_maintenance_dlq_inspect(api_client, entry_id)
        if action == "dlq_reconcile":
            return await alexandria_maintenance_dlq_reconcile(api_client, entry_id)
        if action == "dlq_retry":
            return await alexandria_maintenance_dlq_retry(
                api_client, entry_id, dry_run, reason
            )
        if classification is None:
            raise ValueError("classification is required when action='dlq_retire'")
        return await alexandria_maintenance_dlq_retire(
            api_client, entry_id, reason, classification, retired_by
        )
