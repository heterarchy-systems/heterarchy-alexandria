"""HTTP gateways for operational diagnostics, verification, recovery, and maintenance queues."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from app.cli.gateways.gateway_url_helpers import encode_path_segment, require_nonblank
from app.cli.type_validate.command_option_enums import MaintenanceQueueAction
from app.shared.types.extra_types import JSONObject, JSONValue

if TYPE_CHECKING:
    from app.mcp_server.backend_api_client import AlexandriaApiClient


class OpsStatusHttpGateway:
    """Call backend operational readiness, RAG health, and note verify endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize OpsStatusHttpGateway with a shared backend API client."""
        self._client = client

    async def operational_readiness(self) -> JSONValue:
        """Read operational database, vault, graph, and RAG readiness."""
        return await self._client.get("/operations/readiness")

    async def rag_status(self) -> JSONValue:
        """Read Context RAG FTS, vector, and embedding dependency status."""
        return await self._client.get("/memory/contexts/rag/status")

    async def memory_review(
        self, project: str, after: str | None, limit: int
    ) -> JSONValue:
        """Inspect one bounded page without modifying any sources."""
        from app.memory.interface.schemas.context.memory_review_schema import (
            MemoryReviewQuery,
        )
        from app.shared.serialization.model_codec import schema_payload

        query = MemoryReviewQuery(project=project, after=after, limit=limit)
        return await self._client.get(
            "/memory/contexts/review", params=schema_payload(query, exclude_none=True)
        )

    async def procedure_review(
        self, project: str, note_id: str, expected_source_hash: str
    ) -> JSONValue:
        """Check a specific candidate revision without granting execution."""
        from app.memory.interface.schemas.context.memory_review_schema import (
            ProcedureReviewQuery,
        )
        from app.shared.serialization.model_codec import schema_payload

        query = ProcedureReviewQuery(
            project=project, note_id=note_id, expected_source_hash=expected_source_hash
        )
        return await self._client.get(
            "/memory/contexts/procedure-review", params=schema_payload(query)
        )

    async def verify_note(self, *, payload: JSONObject) -> JSONValue:
        """Run one canonical source, index, and duplicate verification composite.

        Args:
            payload: Selector object containing exactly one of ``identity``, ``note_id``, or ``path``.

        Raises:
            ValueError: When selector fields do not contain exactly one concrete selector.
        """
        selected = sum(
            (
                payload.get("identity") is not None,
                payload.get("note_id") is not None,
                payload.get("path") is not None,
            )
        )
        if selected != 1:
            raise ValueError(
                "verify requires exactly one of identity, note_id, or path"
            )
        body: JSONObject = {
            key: value for key, value in payload.items() if value is not None
        }
        return await self._client.post("/obsidian/verified-upsert/verify", body)


class OpsMaintenanceHttpGateway:
    """Call backend operational recovery, embedding reindex, and maintenance queue endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize OpsMaintenanceHttpGateway with a shared backend API client."""
        self._client = client

    async def recover(self) -> JSONValue:
        """Directly rebuild the Vault metadata index and PostgreSQL graph projection."""
        return await self._client.post("/obsidian/index/rebuild", {})

    async def reindex_embeddings(
        self,
        *,
        requested_by: str,
        source_id: str,
        limit: int,
        force: bool,
    ) -> JSONValue:
        """Queue a bounded asynchronous Context embedding reindex job.

        Args:
            limit: Maximum number of Context chunks to process (1..1000).
            force: Rebuild matching embeddings even when already current.

        Raises:
            ValueError: When text fields are blank or ``limit`` is out of bounds.
        """
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        payload: JSONObject = {
            "requested_by": require_nonblank(requested_by, "requested_by"),
            "source_id": require_nonblank(source_id, "source_id"),
            "limit": limit,
            "force": force,
        }
        return await self._client.post(
            "/operations/maintenance/embedding-reindex/jobs",
            payload,
        )

    async def maintenance_queue(
        self,
        *,
        action: MaintenanceQueueAction,
        job_ids: Sequence[str] | None,
        entry_id: str | None,
        limit: int,
        dry_run: bool,
        reason: str,
    ) -> JSONValue:
        """Inspect queue status, poll job batches, or inspect/retry dead-letter jobs.

        Args:
            job_ids: One to fifty job identifiers when ``action`` is ``jobs``.
            entry_id: Dead-letter job id for ``dlq_inspect`` or ``dlq_retry``.
            limit: Maximum DLQ entries returned when ``action`` is ``dlq_list``.
            dry_run: Preview retry eligibility without requeueing when ``action`` is ``dlq_retry``.
            reason: Operator rationale for ``dlq_retry``.

        Raises:
            ValueError: When required action-specific parameters are missing or invalid.
        """
        if action is MaintenanceQueueAction.QUEUE_STATUS:
            return await self._client.get("/operations/maintenance/queue/status")
        if action is MaintenanceQueueAction.JOBS:
            if not job_ids or len(job_ids) > 50:
                raise ValueError("job_ids must contain 1..50 IDs")
            normalized_ids: list[JSONValue] = [
                require_nonblank(job_id, "job_id") for job_id in job_ids
            ]
            return await self._client.post(
                "/operations/maintenance/jobs/batch-status",
                {"job_ids": normalized_ids},
            )
        if action is MaintenanceQueueAction.DLQ_LIST:
            return await self._client.get(
                "/operations/maintenance/dead-letters",
                params={"limit": max(1, min(limit, 200))},
            )
        target_id = entry_id
        if target_id is None and job_ids and len(job_ids) == 1:
            target_id = job_ids[0]
        if target_id is None:
            raise ValueError(f"entry_id is required when action={action.value!r}")
        encoded_target_id = encode_path_segment(require_nonblank(target_id, "entry_id"))
        if action is MaintenanceQueueAction.DLQ_INSPECT:
            return await self._client.get(
                f"/operations/maintenance/dead-letters/{encoded_target_id}"
            )
        return await self._client.post(
            f"/operations/maintenance/dead-letters/{encoded_target_id}/retry",
            {
                "dry_run": dry_run,
                "reason": require_nonblank(reason, "reason"),
            },
        )
