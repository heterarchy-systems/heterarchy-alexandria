"""HTTP gateways for Memory Steward readiness and compact lifecycles."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from app.cli.gateways.gateway_url_helpers import encode_path_segment
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.shared.types.extra_types import JSONObject, JSONValue

if TYPE_CHECKING:
    from app.mcp_server.backend_api_client import AlexandriaApiClient


class CompactHttpGateway:
    """Call backend Memory Steward readiness, refresh, and read endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize CompactHttpGateway with a shared backend API client."""
        self._client = client

    async def readiness(
        self,
        *,
        project: str | None,
        max_compact_age_days: int,
    ) -> JSONValue:
        """Read Memory Steward compact readiness."""
        params: JSONObject = {"max_compact_age_days": max_compact_age_days}
        if project is not None:
            params["project"] = project
        return await self._client.get(
            "/operations/memory-steward/readiness",
            params=params,
        )

    async def refresh_current(
        self,
        *,
        project: str | None,
        max_compact_age_days: int,
        apply: bool,
        force: bool,
        covered_to: str | None,
        draft_only: bool,
        source_refs: Sequence[Mapping[str, JSONValue]] | None,
        semantic_template: Mapping[str, str] | str | None,
        final_markdown: str | None,
    ) -> JSONValue:
        """Plan or apply a CURRENT or DRAFT Memory Compact refresh.

        Args:
            apply: Persist the replacement compact when refresh is required or forced.
            force: Refresh even when readiness is already fresh.
            covered_to: Optional deterministic ISO-8601 coverage end timestamp.
            draft_only: Create a DRAFT artifact for semantic editing instead of CURRENT.
        """
        payload: JSONObject = {
            "max_compact_age_days": max_compact_age_days,
            "apply": apply,
            "force": force,
            "draft_only": draft_only,
        }
        if project is not None:
            payload["project"] = project
        if covered_to is not None:
            payload["covered_to"] = covered_to
        if source_refs is not None:
            ref_items: list[JSONValue] = [dict(ref) for ref in source_refs]
            payload["source_refs"] = ref_items
        if semantic_template is not None:
            if isinstance(semantic_template, str):
                payload["semantic_template"] = semantic_template
            else:
                template_map: JSONObject = dict(semantic_template)
                payload["semantic_template"] = template_map
        if final_markdown is not None:
            payload["final_markdown"] = final_markdown
        return await self._client.post(
            "/operations/memory-steward/refresh-current-compact",
            payload,
        )

    async def get_compact(
        self,
        *,
        project: str | None,
        compact_id: str | None,
        list_artifacts: bool,
        status: MemoryCompactStatus | None,
        limit: int,
        offset: int,
    ) -> JSONValue:
        """Read the CURRENT compact, read one compact by id, or list paginated compacts.

        Args:
            compact_id: Exact Memory Compact identifier when reading one artifact.
            list_artifacts: List paginated artifacts instead of reading one compact.
            status: Optional lifecycle filter when ``list_artifacts`` is True.
            limit: Maximum number of rows to return when listing artifacts.
            offset: Pagination offset when listing artifacts.
        """
        if list_artifacts:
            query: JSONObject = {
                "limit": min(max(limit, 1), 50),
                "offset": max(offset, 0),
            }
            if project is not None:
                query["project"] = project
            if status is not None:
                query["status"] = status.value
            return await self._client.get("/memory/compacts", params=query)
        if compact_id is not None:
            encoded_id = encode_path_segment(compact_id)
            return await self._client.get(f"/memory/compacts/{encoded_id}")
        current_query: JSONObject | None = (
            None if project is None else {"project": project}
        )
        return await self._client.get("/memory/compacts/current", params=current_query)


class CompactDraftHttpGateway:
    """Call backend Memory Compact draft edit, quality review, and promotion endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize CompactDraftHttpGateway with a shared backend API client."""
        self._client = client

    async def edit_draft(
        self,
        *,
        compact_id: str,
        markdown_body: str,
        expected_draft_hash: str,
    ) -> JSONValue:
        """Replace a DRAFT compact body behind its exact snapshot hash fence.

        Args:
            expected_draft_hash: Observed draft snapshot digest for CAS validation.
        """
        encoded_id = encode_path_segment(compact_id)
        return await self._client.post(
            f"/memory/compacts/{encoded_id}/draft",
            {
                "markdown_body": markdown_body,
                "expected_draft_hash": expected_draft_hash,
            },
        )

    async def review_draft(self, *, compact_id: str) -> JSONValue:
        """Run the backend 20/20 quality rubric against one Memory Compact draft.

        Returns:
            Backend JSON review receipt including ``review_hash`` fence.
        """
        encoded_id = encode_path_segment(compact_id)
        return await self._client.post(f"/memory/compacts/{encoded_id}/review", {})

    async def apply_reviewed(
        self,
        *,
        compact_id: str,
        expected_review_hash: str,
    ) -> JSONValue:
        """Promote one reviewed Memory Compact draft to CURRENT behind its review hash."""
        encoded_id = encode_path_segment(compact_id)
        return await self._client.post(
            f"/memory/compacts/{encoded_id}/mark-current",
            {"expected_review_hash": expected_review_hash},
        )
