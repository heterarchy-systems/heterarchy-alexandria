"""HTTP gateway for Alexandria graph projection care and typed relations."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.cli.gateways.gateway_url_helpers import require_nonblank
from app.cli.type_validate.command_option_enums import GraphCareAction
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianRelationType
from app.shared.types.extra_types import JSONObject, JSONValue

if TYPE_CHECKING:
    from app.mcp_server.backend_api_client import AlexandriaApiClient


class GraphHttpGateway:
    """Call backend graph projection care and typed relation endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize GraphHttpGateway with a shared backend API client."""
        self._client = client

    async def care(
        self,
        *,
        action: GraphCareAction,
        note_id: str | None,
        path: str | None,
        code: str | None,
        limit: int,
        cursor: str | None,
    ) -> JSONValue:
        """Inspect or rebuild graph projection or list link issues.

        Args:
            note_id: Optional source note identifier filter for ``list_issues``.
            path: Optional vault-relative path filter for ``list_issues``.
            code: Optional issue code filter for ``list_issues``.
            cursor: Keyset pagination cursor for ``list_issues``.
        """
        if action is GraphCareAction.PROJECTION_STATUS:
            return await self._client.get("/obsidian/graph/projection/status")
        if action is GraphCareAction.REBUILD_PROJECTION:
            return await self._client.post("/obsidian/graph/projection/rebuild", {})
        params: JSONObject = {}
        if code is not None:
            params["code"] = code
        if note_id is not None:
            params["source_note_id"] = note_id
        if path is not None:
            params["source_path"] = path
        if limit != 50:
            params["limit"] = str(limit)
        if cursor is not None:
            params["cursor"] = cursor
        return await self._client.get("/obsidian/graph/issues", params=params)

    async def relate(
        self,
        *,
        source_note_id: str,
        target_note_id: str,
        relation: ObsidianRelationType,
        idempotency_key: str,
        expected_source_hash: str | None,
    ) -> JSONValue:
        """Persist one typed relation between two existing managed notes.

        Args:
            expected_source_hash: Optional 64-character SHA-256 CAS hash for the source note.

        Raises:
            ValueError: When ``idempotency_key`` is blank.
        """
        normalized_key = require_nonblank(idempotency_key, "idempotency_key")
        payload: JSONObject = {
            "source_note_id": source_note_id,
            "target_note_id": target_note_id,
            "relation": relation.value,
            "idempotency_key": normalized_key,
        }
        if expected_source_hash is not None:
            payload["expected_source_hash"] = expected_source_hash
        return await self._client.post("/obsidian/notes/relate", payload)
