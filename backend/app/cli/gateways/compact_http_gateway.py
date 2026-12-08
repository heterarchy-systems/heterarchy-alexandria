"""HTTP gateways for Memory Steward readiness, temporal coverage, and compact lifecycles."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.cli.gateways.gateway_url_helpers import encode_path_segment
from app.cli.type_validate.command_option_enums import StewardReadinessMode
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.shared.types.extra_types import JSONObject, JSONValue


class CompactHttpGateway:
    """Call backend Memory Steward readiness, coverage, refresh, and read endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize CompactHttpGateway with a shared backend API client.

        Args:
            client: Backend HTTP API client.
        """
        self._client = client

    async def readiness(
        self,
        *,
        mode: StewardReadinessMode = StewardReadinessMode.COMPACT,
        project: str | None = None,
        max_compact_age_days: int = 30,
    ) -> JSONValue:
        """Read Memory Steward readiness, full diagnostics, or circulation seal verdict.

        Args:
            mode: Steward inspection mode (``compact``, ``diagnose``, or ``seal``).
            project: Optional project scope filter used in ``compact`` mode.
            max_compact_age_days: Maximum acceptable age for CURRENT compact freshness.

        Returns:
            Backend JSON readiness, diagnostic, or seal response payload.
        """
        if mode is StewardReadinessMode.DIAGNOSE:
            return await self._client.get("/operations/memory-steward/diagnose")
        if mode is StewardReadinessMode.SEAL:
            return await self._client.get("/operations/memory-steward/seal")
        params: JSONObject = {"max_compact_age_days": max_compact_age_days}
        if project is not None:
            params["project"] = project
        return await self._client.get(
            "/operations/memory-steward/readiness",
            params=params,
        )

    async def temporal_coverage(
        self,
        *,
        project: str,
        start_date: str,
        end_date: str,
        families: Sequence[str] | None = None,
        not_expected: Sequence[Mapping[str, str]] | None = None,
        timezone: str = "Asia/Seoul",
    ) -> JSONValue:
        """Build a deterministic temporal coverage matrix for managed report packets.

        Args:
            project: Project identity whose packets are evaluated.
            start_date: Inclusive ISO start date (``YYYY-MM-DD``).
            end_date: Inclusive ISO end date (``YYYY-MM-DD``).
            families: Optional expected report family names.
            not_expected: Optional explicit ``{"family", "date"}`` calendar exclusions.
            timezone: IANA timezone for open-day and week boundary calculations.

        Returns:
            Backend JSON temporal coverage matrix payload.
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
            exclusions: list[JSONValue] = [
                dict[str, JSONValue](entry) for entry in not_expected
            ]
            payload["not_expected"] = exclusions
        return await self._client.post("/obsidian/vault/temporal-coverage", payload)

    async def refresh_current(
        self,
        *,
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
        """Plan or apply a CURRENT or DRAFT Memory Compact refresh.

        Args:
            project: Optional project scope filter for the compact.
            max_compact_age_days: Maximum acceptable age in days for the CURRENT compact.
            apply: Persist the replacement compact when refresh is required or forced.
            force: Refresh even when readiness is already fresh.
            covered_to: Optional deterministic ISO-8601 coverage end timestamp.
            draft_only: Create a DRAFT artifact for semantic editing instead of CURRENT.
            source_refs: Optional explicit source reference mappings.
            semantic_template: Optional project-specific section map or Markdown template.
            final_markdown: Optional final agent-edited Markdown body.

        Returns:
            Backend JSON refresh plan, creation receipt, and post-refresh readiness.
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
                template_map: JSONObject = {
                    str(key): value for key, value in semantic_template.items()
                }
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
        project: str | None = None,
        compact_id: str | None = None,
        list_artifacts: bool = False,
        status: MemoryCompactStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> JSONValue:
        """Read the CURRENT compact, read one compact by id, or list paginated compacts.

        Args:
            project: Optional project scope filter.
            compact_id: Exact Memory Compact identifier when reading one artifact.
            list_artifacts: List paginated artifacts instead of reading one compact.
            status: Optional lifecycle filter when ``list_artifacts`` is True.
            limit: Maximum number of rows to return when listing artifacts.
            offset: Pagination offset when listing artifacts.

        Returns:
            Backend JSON compact or paginated compact list payload.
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
        """Initialize CompactDraftHttpGateway with a shared backend API client.

        Args:
            client: Backend HTTP API client.
        """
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
            compact_id: Canonical Memory Compact draft identifier.
            markdown_body: Final semantic Markdown body to persist.
            expected_draft_hash: Observed draft snapshot digest for CAS validation.

        Returns:
            Backend JSON updated draft payload requiring fresh review.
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

        Args:
            compact_id: Memory Compact identifier to review.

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
        """Promote one reviewed Memory Compact draft to CURRENT behind its review hash.

        Args:
            compact_id: Memory Compact identifier to promote.
            expected_review_hash: Review receipt hash admitted by a prior review call.

        Returns:
            Backend JSON promoted CURRENT Memory Compact payload.
        """
        encoded_id = encode_path_segment(compact_id)
        return await self._client.post(
            f"/memory/compacts/{encoded_id}/mark-current",
            {"expected_review_hash": expected_review_hash},
        )
