"""Context Vault MCP HTTP gateway for budgeted context briefs."""

from __future__ import annotations

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefRequest,
)
from app.shared.serialization.model_codec import schema_payload
from app.shared.types.extra_types import JSONValue


async def alexandria_context_brief(
    client: AlexandriaApiClient,
    request: ContextBriefRequest,
) -> JSONValue:
    """Build a budgeted model-delivery context brief through the backend API.

    Args:
        client: Backend HTTP client.
        request: Validated Context brief boundary contract.

    Returns:
        Backend budgeted brief response payload.
    """
    payload = schema_payload(request, exclude_none=True)
    if payload.get("include_scopes") == []:
        del payload["include_scopes"]
    if payload.get("include_lifecycle_statuses") == []:
        del payload["include_lifecycle_statuses"]
    if payload.get("prefer_memory_functions") == []:
        del payload["prefer_memory_functions"]
    if payload.get("previously_delivered") == []:
        del payload["previously_delivered"]
    return await client.post("/memory/contexts/retrieval/brief", payload)
