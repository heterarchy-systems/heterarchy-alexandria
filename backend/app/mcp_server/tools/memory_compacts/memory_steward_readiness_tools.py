"""Thin HTTP gateways for Memory Steward readiness and compact refresh."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.shared.types.extra_types import JSONObject, JSONValue


async def alexandria_memory_steward_readiness(
    client: AlexandriaApiClient,
    project: str | None = None,
    max_compact_age_days: int = 30,
) -> JSONValue:
    """Return one Memory Steward readiness summary from the backend owner.

    Args:
        client: Backend HTTP client.
        project: Optional project filter for the current compact.
        max_compact_age_days: Maximum acceptable age for the current compact.

    Returns:
        Readiness summary composed from RAG health and the current Memory Compact.
    """
    params: JSONObject = {"max_compact_age_days": max_compact_age_days}
    if project is not None:
        params["project"] = project
    return await client.get("/operations/memory-steward/readiness", params=params)


async def alexandria_memory_steward_refresh_current_compact(
    client: AlexandriaApiClient,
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
    """Plan or apply a CURRENT Memory Compact refresh through the backend owner.

    Args:
        client: Backend HTTP client.
        project: Optional project filter for the compact.
        max_compact_age_days: Maximum acceptable age for the current compact.
        apply: Create the compact when refresh is required or forced.
        force: Create a compact even when readiness is already fresh.
        covered_to: Optional deterministic coverage end timestamp.
        draft_only: Create a DRAFT for semantic editing instead of CURRENT.
        source_refs: Optional project-specific source references.
        semantic_template: Optional project-specific section content.
        final_markdown: Optional final agent-edited Markdown body.

    Returns:
        Refresh plan, optional creation result, and post-refresh readiness.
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
        payload["source_refs"] = [dict(ref) for ref in source_refs]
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
    return await client.post(
        "/operations/memory-steward/refresh-current-compact",
        payload,
    )
