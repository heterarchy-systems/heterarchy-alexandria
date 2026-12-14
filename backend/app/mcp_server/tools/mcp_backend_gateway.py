"""Protocol and HTTP implementation for Core-5 MCP backend tool dispatch."""

from __future__ import annotations

from typing import Protocol

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.contexts.context_backend_gateway import (
    alexandria_context_brief,
)
from app.mcp_server.tools.contexts.recall_backend_gateway import alexandria_recall
from app.mcp_server.tools.obsidian.obsidian_backend_gateway import (
    ObsidianNoteReadGateway,
)
from app.mcp_server.tools.obsidian.obsidian_relation_backend_gateway import (
    alexandria_relate,
)
from app.mcp_server.tools.obsidian.verified_upsert.verified_upsert_backend_gateway import (
    alexandria_verified_upsert,
)
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefRequest,
)
from app.memory.interface.schemas.context.recall_request_schema import (
    RecallRequestSchema,
)
from app.memory.interface.schemas.context.recall_response_schema import (
    RecallResponseSchema,
)
from app.obsidian.interface.schemas.obsidian.obsidian_relation_schema import (
    ObsidianRelateRequestSchema,
    ObsidianRelateResponse,
)
from app.obsidian.interface.schemas.obsidian.obsidian_verified_upsert_schema import (
    ObsidianVerifiedUpsertRequestSchema,
    ObsidianVerifiedUpsertResponse,
)
from app.shared.types.extra_types import JSONValue


# protocol-contract: structural-seam
class McpBackendGateway(Protocol):
    """Unified async dispatch boundary for the Core-5 Alexandria MCP tools."""

    async def context_brief(self, request: ContextBriefRequest) -> JSONValue:
        """Build a budgeted model-delivery context brief.

        Args:
            request: Validated Context brief boundary contract.

        Returns:
            Serialized budgeted brief response payload.
        """
        ...

    async def recall(
        self,
        request: RecallRequestSchema,
    ) -> RecallResponseSchema:
        """Execute high-level multi-scope memory recall.

        Args:
            request: Validated high-level recall request contract.

        Returns:
            Typed recall response payload.
        """
        ...

    async def read_note(
        self,
        *,
        note_id: str | None = None,
        path: str | None = None,
        raw: bool = False,
    ) -> JSONValue:
        """Read one Alexandria-managed Obsidian note in parsed or raw mode.

        Args:
            note_id: Optional stable note identifier.
            path: Optional vault-relative Markdown path.
            raw: Whether to read exact raw source bytes and diagnostics.

        Returns:
            Serialized parsed or raw note response payload.
        """
        ...

    async def verified_upsert(
        self,
        request: ObsidianVerifiedUpsertRequestSchema,
    ) -> ObsidianVerifiedUpsertResponse:
        """Resolve and persist one logical note with readback verification.

        Args:
            request: Validated logical verified-upsert request contract.

        Returns:
            Typed verified-upsert receipt payload.
        """
        ...

    async def relate(
        self,
        request: ObsidianRelateRequestSchema,
    ) -> ObsidianRelateResponse:
        """Persist one typed relation between two existing managed notes.

        Args:
            request: Validated relation mutation request contract.

        Returns:
            Typed relation mutation and verification response payload.
        """
        ...


class HttpMcpBackendGateway:
    """HTTP-backed MCP tool gateway delegating through AlexandriaApiClient."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize the HTTP MCP gateway.

        Args:
            client: Backend HTTP client for outbound API calls.
        """
        self._client = client

    async def context_brief(self, request: ContextBriefRequest) -> JSONValue:
        """Build a budgeted context brief over the backend HTTP API.

        Args:
            request: Validated Context brief boundary contract.

        Returns:
            Backend budgeted brief response payload.
        """
        return await alexandria_context_brief(self._client, request)

    async def recall(
        self,
        request: RecallRequestSchema,
    ) -> RecallResponseSchema:
        """Execute high-level recall over the backend HTTP API.

        Args:
            request: Validated high-level recall request contract.

        Returns:
            Validated high-level recall response payload.
        """
        return await alexandria_recall(self._client, request)

    async def read_note(
        self,
        *,
        note_id: str | None = None,
        path: str | None = None,
        raw: bool = False,
    ) -> JSONValue:
        """Read one Obsidian note in parsed or raw mode over the backend HTTP API.

        Args:
            note_id: Optional stable note identifier.
            path: Optional vault-relative Markdown path.
            raw: Whether to read exact raw source bytes and diagnostics.

        Returns:
            Backend parsed or raw note read payload.
        """
        if raw:
            return await ObsidianNoteReadGateway.read_note_raw(
                self._client,
                note_id,
                path,
            )
        return await ObsidianNoteReadGateway.read_note(
            self._client,
            note_id,
            path,
        )

    async def verified_upsert(
        self,
        request: ObsidianVerifiedUpsertRequestSchema,
    ) -> ObsidianVerifiedUpsertResponse:
        """Execute logical verified upsert over the backend HTTP API.

        Args:
            request: Validated logical verified-upsert request contract.

        Returns:
            Validated verified-upsert response payload.
        """
        return await alexandria_verified_upsert(self._client, request)

    async def relate(
        self,
        request: ObsidianRelateRequestSchema,
    ) -> ObsidianRelateResponse:
        """Persist one typed note relation over the backend HTTP API.

        Args:
            request: Validated relation mutation request contract.

        Returns:
            Validated relation mutation response payload.
        """
        return await alexandria_relate(self._client, request)
