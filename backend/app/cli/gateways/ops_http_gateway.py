"""HTTP gateways for operational diagnostics, verification, recovery, and maintenance queues."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import quote

from app.cli.type_validate.command_option_enums import MaintenanceQueueAction
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterRetirementClassification,
)
from app.shared.types.extra_types import JSONObject, JSONValue

_HEX_DIGITS = frozenset("0123456789abcdef")


def _normalize_nonblank(value: str, field_name: str) -> str:
    """Validate and strip a required non-blank CLI string input.

    Args:
        value: Candidate text input.
        field_name: Field name used in validation errors.

    Returns:
        Stripped non-empty string.

    Raises:
        ValueError: When the value is empty or whitespace-only.
    """
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be blank")
    return normalized


class OpsStatusHttpGateway:
    """Call backend operational readiness, RAG health, skill contract, and verify endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize OpsStatusHttpGateway with a shared backend API client.

        Args:
            client: Backend HTTP API client.
        """
        self._client = client

    async def operational_readiness(self) -> JSONValue:
        """Read operational database, vault, graph, and RAG readiness.

        Returns:
            Backend JSON operational readiness payload.
        """
        return await self._client.get("/operations/readiness")

    async def rag_status(self) -> JSONValue:
        """Read Context RAG FTS, vector, and embedding dependency status.

        Returns:
            Backend JSON RAG status payload.
        """
        return await self._client.get("/memory/contexts/rag/status")

    async def skill_contract_status(self) -> JSONValue:
        """Compare repository skill contracts with the live runtime toolset.

        Returns:
            Backend JSON skill contract compatibility report.
        """
        return await self._client.get("/operations/skills/contract-status")

    async def verify_note(self, *, payload: JSONObject) -> JSONValue:
        """Run one canonical source, index, and duplicate verification composite.

        Args:
            payload: Selector object containing exactly one of ``identity``, ``note_id``, or ``path``.

        Returns:
            Backend JSON verification diagnostic payload.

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
        """Initialize OpsMaintenanceHttpGateway with a shared backend API client.

        Args:
            client: Backend HTTP API client.
        """
        self._client = client

    async def recover(
        self,
        *,
        dry_run: bool = True,
        trigger: str = "manual",
        actor: str = "Hermes",
        idempotency_key: str | None = None,
        parent_run_id: str | None = None,
        expected_plan_hash: str | None = None,
        run_id: str | None = None,
        reindex_vault: bool = False,
    ) -> JSONValue:
        """Plan/apply recovery, inspect an existing recovery run, or rebuild the vault index.

        Args:
            dry_run: Build a read-only recovery plan when True; apply when False.
            trigger: Recovery plan or run trigger label.
            actor: Operator or agent requesting recovery.
            idempotency_key: Optional for planning; required when ``dry_run`` is False.
            parent_run_id: Optional parent recovery run identifier.
            expected_plan_hash: Exact 64-char hex plan hash required when applying.
            run_id: Existing recovery run identifier to inspect instead of planning/applying.
            reindex_vault: Trigger direct Vault metadata index rebuild when True.

        Returns:
            Backend JSON recovery plan, run, persisted run snapshot, or reindex summary.

        Raises:
            ValueError: When apply arguments lack a valid idempotency key or plan hash.
        """
        if run_id is not None:
            encoded_run_id = quote(run_id, safe="")
            return await self._client.get(f"/operations/recovery/runs/{encoded_run_id}")
        if reindex_vault:
            return await self._client.post("/obsidian/index/rebuild", {})
        if dry_run:
            plan_payload: JSONObject = {"trigger": trigger, "actor": actor}
            if idempotency_key is not None:
                plan_payload["idempotency_key"] = idempotency_key
            if parent_run_id is not None:
                plan_payload["parent_run_id"] = parent_run_id
            return await self._client.post("/operations/recovery/plan", plan_payload)
        if idempotency_key is None or not idempotency_key.strip():
            raise ValueError(
                "idempotency_key is required when recovery apply is enabled"
            )
        if (
            expected_plan_hash is None
            or len(expected_plan_hash) != 64
            or any(char not in _HEX_DIGITS for char in expected_plan_hash)
        ):
            raise ValueError("expected_plan_hash is required for recovery apply")
        run_payload: JSONObject = {
            "trigger": trigger,
            "actor": actor,
            "idempotency_key": idempotency_key.strip(),
            "expected_plan_hash": expected_plan_hash,
        }
        if parent_run_id is not None:
            run_payload["parent_run_id"] = parent_run_id
        return await self._client.post("/operations/recovery/runs", run_payload)

    async def reindex_embeddings(
        self,
        *,
        requested_by: str = "cli",
        source_id: str = "manual",
        limit: int = 250,
        force: bool = False,
    ) -> JSONValue:
        """Queue a bounded asynchronous Context embedding reindex job.

        Args:
            requested_by: Operator or automation identity recorded on the job.
            source_id: Stable source identifier used for duplicate suppression.
            limit: Maximum number of Context chunks to process (1..1000).
            force: Rebuild matching embeddings even when already current.

        Returns:
            Backend JSON queued maintenance job snapshot.

        Raises:
            ValueError: When text fields are blank or ``limit`` is out of bounds.
        """
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        payload: JSONObject = {
            "requested_by": _normalize_nonblank(requested_by, "requested_by"),
            "source_id": _normalize_nonblank(source_id, "source_id"),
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
        action: MaintenanceQueueAction = MaintenanceQueueAction.QUEUE_STATUS,
        job_ids: Sequence[str] | None = None,
        entry_id: str | None = None,
        limit: int = 50,
        dry_run: bool = True,
        reason: str = "operator inspection",
        classification: MaintenanceDeadLetterRetirementClassification | None = None,
        retired_by: str = "cli",
    ) -> JSONValue:
        """Inspect queue status, poll job batches, or reconcile/retry/retire DLQ entries.

        Args:
            action: Maintenance queue or dead-letter operation to run.
            job_ids: One to fifty job identifiers when ``action`` is ``jobs``.
            entry_id: Dead-letter entry id for inspect, reconcile, retry, or retire.
            limit: Maximum DLQ entries returned when ``action`` is ``dlq_list``.
            dry_run: Preview retry eligibility without requeueing when ``action`` is ``dlq_retry``.
            reason: Operator rationale for ``dlq_retry`` or ``dlq_retire``.
            classification: Terminal classification required for ``dlq_retire``.
            retired_by: Retiring actor recorded for ``dlq_retire``.

        Returns:
            Backend JSON queue status, job batch states, or DLQ evidence/receipt payload.

        Raises:
            ValueError: When required action-specific parameters are missing or invalid.
        """
        if action is MaintenanceQueueAction.QUEUE_STATUS:
            return await self._client.get("/operations/maintenance/queue/status")
        if action is MaintenanceQueueAction.JOBS:
            if not job_ids or len(job_ids) > 50:
                raise ValueError("job_ids must contain 1..50 IDs")
            normalized_ids: list[JSONValue] = [
                _normalize_nonblank(job_id, "job_id") for job_id in job_ids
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
        if entry_id is None:
            raise ValueError(f"entry_id is required when action={action.value!r}")
        encoded_entry_id = quote(_normalize_nonblank(entry_id, "entry_id"), safe="")
        if action is MaintenanceQueueAction.DLQ_INSPECT:
            return await self._client.get(
                f"/operations/maintenance/dead-letters/{encoded_entry_id}"
            )
        if action is MaintenanceQueueAction.DLQ_RECONCILE:
            return await self._client.post(
                f"/operations/maintenance/dead-letters/{encoded_entry_id}/reconcile",
                {},
            )
        if action is MaintenanceQueueAction.DLQ_RETRY:
            return await self._client.post(
                f"/operations/maintenance/dead-letters/{encoded_entry_id}/retry",
                {
                    "dry_run": dry_run,
                    "reason": _normalize_nonblank(reason, "reason"),
                },
            )
        if classification is None:
            raise ValueError("classification is required when action='dlq_retire'")
        return await self._client.post(
            f"/operations/maintenance/dead-letters/{encoded_entry_id}/retire",
            {
                "reason": _normalize_nonblank(reason, "reason"),
                "classification": classification.value,
                "retired_by": _normalize_nonblank(retired_by, "retired_by"),
            },
        )
