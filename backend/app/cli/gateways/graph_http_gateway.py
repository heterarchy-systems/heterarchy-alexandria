"""HTTP gateway for Alexandria graph projection, orphan census, and typed relations."""

from __future__ import annotations

from app.cli.type_validate.command_option_enums import GraphCareAction, OrphanDecision
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianRelationType
from app.shared.types.extra_types import JSONObject, JSONValue


class GraphHttpGateway:
    """Call backend graph projection care, orphan census, and typed relation endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize GraphHttpGateway with a shared backend API client.

        Args:
            client: Backend HTTP API client.
        """
        self._client = client

    async def care(
        self,
        *,
        action: GraphCareAction = GraphCareAction.PROJECTION_STATUS,
        project: str | None = None,
        note_id: str | None = None,
        path: str | None = None,
        code: str | None = None,
        decision: OrphanDecision | None = None,
        reason: str | None = None,
        acknowledged_by: str = "agent",
        limit: int = 50,
        cursor: str | None = None,
    ) -> JSONValue:
        """Inspect or rebuild graph projection, audit link/orphan debt, or suggest relations.

        Args:
            action: Graph care operation to execute.
            project: Optional project filter for ``list_orphans``.
            note_id: Note identifier for issues, status, acknowledge, or suggestions.
            path: Vault-relative path for issues or ``suggest_relations``.
            code: Optional issue code filter for ``list_issues``.
            decision: Orphan disposition required for ``acknowledge_orphan``.
            reason: Rationale required when acknowledging ``IGNORED_WITH_REASON``.
            acknowledged_by: Operator or agent identity for ``acknowledge_orphan``.
            limit: Maximum records or relation candidates to return.
            cursor: Keyset pagination cursor for ``list_issues`` or ``list_orphans``.

        Returns:
            Backend JSON graph projection, issue page, orphan census, or candidates payload.

        Raises:
            ValueError: When required action-specific identifiers are missing.
        """
        if action is GraphCareAction.PROJECTION_STATUS:
            return await self._client.get("/obsidian/graph/projection/status")
        if action is GraphCareAction.REBUILD_PROJECTION:
            return await self._client.post("/obsidian/graph/projection/rebuild", {})
        if action is GraphCareAction.LIST_ISSUES:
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
        if action is GraphCareAction.LIST_ORPHANS:
            orphan_payload: JSONObject = {"limit": limit}
            if project is not None:
                orphan_payload["project"] = project
            if cursor is not None:
                orphan_payload["cursor"] = cursor
            return await self._client.post("/obsidian/graph/orphans", orphan_payload)
        if action is GraphCareAction.ORPHAN_STATUS:
            if note_id is None:
                raise ValueError("note_id is required for orphan_status")
            return await self._client.post(
                "/obsidian/graph/orphans/status",
                {"note_id": note_id},
            )
        if action is GraphCareAction.ACKNOWLEDGE_ORPHAN:
            if note_id is None or decision is None:
                raise ValueError(
                    "note_id and decision are required for acknowledge_orphan"
                )
            ack_payload: JSONObject = {
                "note_id": note_id,
                "decision": decision.value,
                "acknowledged_by": acknowledged_by,
            }
            if reason is not None:
                ack_payload["reason"] = reason
            return await self._client.post(
                "/obsidian/graph/orphans/acknowledge",
                ack_payload,
            )
        if note_id is None and path is None:
            raise ValueError("note_id or path is required for suggest_relations")
        suggest_payload: JSONObject = {"limit": min(max(limit, 1), 50)}
        if note_id is not None:
            suggest_payload["note_id"] = note_id
        if path is not None:
            suggest_payload["path"] = path
        return await self._client.post(
            "/obsidian/graph/orphans/suggest-relations",
            suggest_payload,
        )

    async def relate(
        self,
        *,
        source_note_id: str,
        target_note_id: str,
        relation: ObsidianRelationType,
        idempotency_key: str,
        expected_source_hash: str | None = None,
    ) -> JSONValue:
        """Persist one typed relation between two existing managed notes.

        Args:
            source_note_id: Existing source note identifier.
            target_note_id: Existing target note identifier.
            relation: Typed frontmatter relation kind.
            idempotency_key: Replay-safe key for this relation mutation.
            expected_source_hash: Optional 64-character SHA-256 CAS hash for the source note.

        Returns:
            Backend JSON relation mutation and readback verification payload.

        Raises:
            ValueError: When ``idempotency_key`` is blank.
        """
        normalized_key = idempotency_key.strip()
        if not normalized_key:
            raise ValueError("idempotency_key must not be blank")
        payload: JSONObject = {
            "source_note_id": source_note_id,
            "target_note_id": target_note_id,
            "relation": relation.value,
            "idempotency_key": normalized_key,
        }
        if expected_source_hash is not None:
            payload["expected_source_hash"] = expected_source_hash
        return await self._client.post("/obsidian/notes/relate", payload)
