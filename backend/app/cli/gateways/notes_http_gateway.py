"""HTTP gateway for Alexandria-managed Obsidian note reads, mutations, and moves."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from app.cli.gateways.gateway_url_helpers import encode_path_segment
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianFrontmatterMode,
    ObsidianWriteMatchBy,
)
from app.shared.types.extra_types import JSONObject, JSONValue

if TYPE_CHECKING:
    from app.mcp_server.backend_api_client import AlexandriaApiClient


def _strip_write_body_echo(response: JSONValue) -> JSONValue:
    """Omit full Markdown body echo on write receipts when caller supplied content.

    Returns:
        Receipt without ``body`` and with ``body_omitted=True`` stamped when present.
    """
    if not isinstance(response, dict) or "body" not in response:
        return response
    trimmed: JSONObject = {
        key: value for key, value in response.items() if key != "body"
    }
    trimmed["body_omitted"] = True
    return trimmed


def _build_note_write_payload(
    *,
    title: str,
    body: str,
    alexandria_type: AlexandriaNoteType,
    match_by: ObsidianWriteMatchBy,
    note_id: str | None,
    path: str | None,
    project: str | None,
    tags: list[str] | None,
    status: str | None,
    source: str | None,
    frontmatter: JSONObject | None,
    frontmatter_mode: ObsidianFrontmatterMode,
    expected_content_hash: str | None,
) -> JSONObject:
    """Construct the JSON request payload for note create and update endpoints.

    Args:
        match_by: Exact selector matching mode (``note_id`` or ``path``).
        path: Optional vault-relative path.
    """
    payload: JSONObject = {
        "title": title,
        "body": body,
        "alexandria_type": alexandria_type.value,
        "match_by": match_by.value,
        "frontmatter_mode": frontmatter_mode.value,
    }
    if tags is not None:
        payload["tags"] = [*tags]
    if status is not None:
        payload["status"] = status
    if source is not None:
        payload["source"] = source
    if frontmatter is not None:
        payload["frontmatter"] = frontmatter
    if note_id is not None:
        payload["id"] = note_id
    if path is not None:
        payload["path"] = path
    if project is not None:
        payload["project"] = project
    if expected_content_hash is not None:
        payload["expected_content_hash"] = expected_content_hash
    return payload


class NotesCrudHttpGateway:
    """Call backend Obsidian note read, create, update, and body-patch endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize NotesCrudHttpGateway with a shared backend API client."""
        self._client = client

    async def read_note(
        self,
        *,
        note_id: str | None,
        path: str | None,
        raw: bool,
    ) -> JSONValue:
        """Read one Alexandria-managed note by id or path, optionally as raw bytes.

        Args:
            path: Vault-relative Markdown path.
            raw: Read exact raw source even when frontmatter fails to parse.

        Raises:
            ValueError: When neither ``note_id`` nor ``path`` is supplied.
        """
        if path is None and note_id is None:
            raise ValueError("note_id or path is required")
        if note_id is not None and path is None and not raw:
            return await self._client.get(
                f"/obsidian/notes/{encode_path_segment(note_id)}"
            )
        params: JSONObject = {}
        if raw:
            params["raw"] = True
        if path is not None:
            params["path"] = path
        if raw and note_id is not None:
            params["note_id"] = note_id
        return await self._client.get("/obsidian/notes", params=params)

    async def create_note(
        self,
        *,
        title: str,
        body: str,
        alexandria_type: AlexandriaNoteType,
        match_by: ObsidianWriteMatchBy,
        note_id: str | None,
        path: str | None,
        project: str | None,
        tags: list[str] | None,
        status: str,
        source: str,
        frontmatter: JSONObject | None,
        frontmatter_mode: ObsidianFrontmatterMode,
    ) -> JSONValue:
        """Create one managed note without echoing body bytes.

        Args:
            path: Optional vault-relative destination path.

        Returns:
            Backend JSON create response with ``body`` omitted when echoed.
        """
        payload = _build_note_write_payload(
            title=title,
            body=body,
            alexandria_type=alexandria_type,
            match_by=match_by,
            note_id=note_id,
            path=path,
            project=project,
            tags=tags,
            status=status,
            source=source,
            frontmatter=frontmatter,
            frontmatter_mode=frontmatter_mode,
            expected_content_hash=None,
        )
        response = await self._client.post("/obsidian/notes/create", payload)
        return _strip_write_body_echo(response)

    async def patch_note_body(
        self,
        *,
        path: str,
        expected_content_hash: str,
        old_text: str | None,
        new_text: str | None,
        replacements: Sequence[Mapping[str, str]] | None,
    ) -> JSONValue:
        """Apply bounded exact-span body patches behind a raw-source hash CAS.

        Args:
            path: Target vault-relative Markdown path.
            expected_content_hash: Compare-and-swap SHA-256 content hash.
            new_text: Replacement text for ``old_text`` (empty string deletes span).
            replacements: Sequence of ``{"old_text", "new_text"}`` patch objects.

        Returns:
            Backend JSON patch receipt with ``body`` omitted when echoed.

        Raises:
            ValueError: When replacement spans are missing or malformed.
        """
        spans: list[JSONValue] = []
        if old_text is not None:
            if new_text is None:
                raise ValueError("new_text is required when old_text is supplied")
            spans.append({"old_text": old_text, "new_text": new_text})
        if replacements is not None:
            for item in replacements:
                if "old_text" not in item or "new_text" not in item:
                    raise ValueError(
                        "Each replacement must contain old_text and new_text"
                    )
                spans.append(
                    {
                        "old_text": item["old_text"],
                        "new_text": item["new_text"],
                    }
                )
        if not spans:
            raise ValueError("At least one replacement span is required")
        response = await self._client.post(
            "/obsidian/notes/update",
            {
                "path": path,
                "expected_content_hash": expected_content_hash,
                "replacements": spans,
            },
        )
        return _strip_write_body_echo(response)

    async def write_note_update(
        self,
        *,
        title: str,
        body: str,
        alexandria_type: AlexandriaNoteType,
        match_by: ObsidianWriteMatchBy,
        note_id: str | None,
        path: str | None,
        expected_content_hash: str | None,
        project: str | None,
        tags: list[str] | None,
        status: str | None,
        source: str | None,
        frontmatter: JSONObject | None,
        frontmatter_mode: ObsidianFrontmatterMode,
        upsert: bool,
    ) -> JSONValue:
        """Perform a full note update or upsert behind optional CAS (required on existing).

        Args:
            note_id: Target note identifier when matching by id.
            path: Target vault-relative Markdown path.
            expected_content_hash: Compare-and-swap SHA-256 content hash.
            upsert: Set ``upsert=True`` on ``/obsidian/notes/update`` to create when missing.

        Returns:
            Backend JSON mutation receipt with ``body`` omitted when echoed.
        """
        payload = _build_note_write_payload(
            title=title,
            body=body,
            alexandria_type=alexandria_type,
            match_by=match_by,
            note_id=note_id,
            path=path,
            project=project,
            tags=tags,
            status=status,
            source=source,
            frontmatter=frontmatter,
            frontmatter_mode=frontmatter_mode,
            expected_content_hash=expected_content_hash,
        )
        payload["upsert"] = upsert
        response = await self._client.post("/obsidian/notes/update", payload)
        return _strip_write_body_echo(response)


class NotesMaintenanceHttpGateway:
    """Call backend Obsidian note repair and safe move-plan endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize NotesMaintenanceHttpGateway with a shared backend API client."""
        self._client = client

    async def repair_note(
        self,
        *,
        path: str,
        expected_content_hash: str,
        replacement_frontmatter: JSONObject | None,
        raw_content: str | None,
    ) -> JSONValue:
        """Repair frontmatter while preserving body bytes, or replace raw source behind CAS.

        Args:
            path: Vault-relative Markdown path of the note to repair.
            expected_content_hash: Raw-source SHA-256 hash observed before repair.

        Raises:
            ValueError: When both or neither of ``replacement_frontmatter`` and ``raw_content`` are set.
        """
        if (replacement_frontmatter is None) == (raw_content is None):
            raise ValueError(
                "Provide exactly one of replacement_frontmatter or raw_content"
            )
        payload: JSONObject = {
            "path": path,
            "expected_content_hash": expected_content_hash,
        }
        if replacement_frontmatter is not None:
            payload["replacement_frontmatter"] = replacement_frontmatter
            payload["preserve_body_bytes"] = True
            return await self._client.post("/obsidian/notes/repair", payload)
        payload["raw_content"] = raw_content
        return _strip_write_body_echo(
            await self._client.post("/obsidian/notes/repair", payload)
        )

    async def move_plan(
        self,
        *,
        moves: Sequence[Mapping[str, str]],
        apply: bool,
        report_path: str | None,
        reindex: bool,
        verification_query: str | None,
    ) -> JSONValue:
        """Preview a dry-run safe move plan or execute explicit vault note moves.

        Args:
            moves: Explicit ``{"source_path", "destination_path", "reason"}`` descriptors.
            apply: Execute moves and link rewrites when True; dry-run plan when False.
            report_path: Optional vault-relative report output path when applying.
            reindex: Whether to reindex the vault after applying moves.
            verification_query: Optional post-move verification query when applying.

        Raises:
            ValueError: When any move descriptor lacks required keys.
        """
        move_items: list[JSONValue] = []
        for move in moves:
            if (
                "source_path" not in move
                or "destination_path" not in move
                or "reason" not in move
            ):
                raise ValueError(
                    "Each move requires source_path, destination_path, and reason"
                )
            move_items.append(
                {
                    "source_path": move["source_path"],
                    "destination_path": move["destination_path"],
                    "reason": move["reason"],
                }
            )
        if apply:
            payload: JSONObject = {"moves": move_items, "reindex": reindex}
            if report_path is not None:
                payload["report_path"] = report_path
            if verification_query is not None:
                payload["verification_query"] = verification_query
            return await self._client.post("/obsidian/vault/apply-moves", payload)
        return await self._client.post(
            "/obsidian/vault/move-plan",
            {"moves": move_items},
        )
