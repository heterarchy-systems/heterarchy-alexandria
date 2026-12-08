"""HTTP gateway for Alexandria-managed Obsidian note reads, mutations, moves, and outcomes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.cli.gateways.gateway_url_helpers import encode_path_segment, require_nonblank
from app.cli.type_validate.command_option_enums import MutationOperationKindOption
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianContextLifecycleStatus,
    ObsidianFrontmatterMode,
    ObsidianWriteMatchBy,
)
from app.shared.types.extra_types import JSONObject, JSONValue


def _strip_write_body_echo(response: JSONValue) -> JSONValue:
    """Omit full Markdown body echo on write receipts when caller supplied content.

    Args:
        response: Backend write response payload.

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
    tags: Sequence[str] | str | None,
    status: str | None,
    source: str | None,
    frontmatter: JSONObject | None,
    frontmatter_mode: ObsidianFrontmatterMode,
    expected_content_hash: str | None = None,
    idempotency_key: str | None = None,
) -> JSONObject:
    """Construct the JSON request payload for note create, update, or upsert endpoints.

    Args:
        title: Human-readable note title.
        body: Markdown body content without frontmatter fences.
        alexandria_type: Canonical Alexandria note classification.
        match_by: Exact selector matching mode (``note_id`` or ``path``).
        note_id: Optional stable note identifier.
        path: Optional vault-relative path.
        project: Optional project scope slug.
        tags: Optional sequence of tags or comma-separated tag string.
        status: Optional lifecycle status recorded in frontmatter.
        source: Optional provenance source label.
        frontmatter: Optional custom frontmatter mapping.
        frontmatter_mode: Merge or replace strategy for custom frontmatter.
        expected_content_hash: Optional compare-and-swap content hash.
        idempotency_key: Optional retry-stable mutation key.

    Returns:
        JSON payload dictionary matching backend write route schemas.
    """
    payload: JSONObject = {
        "title": title,
        "body": body,
        "alexandria_type": alexandria_type.value,
        "match_by": match_by.value,
        "frontmatter_mode": frontmatter_mode.value,
    }
    if tags is not None:
        payload["tags"] = tags if isinstance(tags, str) else list(tags)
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
    if idempotency_key is not None:
        payload["idempotency_key"] = idempotency_key
    return payload


class NotesCrudHttpGateway:
    """Call backend Obsidian note read, create, update, and body-patch endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize NotesCrudHttpGateway with a shared backend API client.

        Args:
            client: Backend HTTP API client.
        """
        self._client = client

    async def read_note(
        self,
        *,
        note_id: str | None = None,
        path: str | None = None,
        raw: bool = False,
    ) -> JSONValue:
        """Read one Alexandria-managed note by id or path, optionally as raw bytes.

        Args:
            note_id: Stable note identifier.
            path: Vault-relative Markdown path.
            raw: Read exact raw source even when frontmatter fails to parse.

        Returns:
            Backend JSON parsed note or raw-source read response.

        Raises:
            ValueError: When neither ``note_id`` nor ``path`` is supplied.
        """
        if path is None and note_id is None:
            raise ValueError("note_id or path is required")
        if raw:
            params: JSONObject = {}
            if path is not None:
                params["path"] = path
            if note_id is not None:
                params["note_id"] = note_id
            return await self._client.get("/obsidian/notes/raw", params=params)
        if path is not None:
            return await self._client.get(
                "/obsidian/notes/by-path",
                params={"path": path},
            )
        if note_id is None:
            raise ValueError("note_id or path is required")
        return await self._client.get(f"/obsidian/notes/{encode_path_segment(note_id)}")

    async def create_note(
        self,
        *,
        title: str,
        body: str,
        alexandria_type: AlexandriaNoteType,
        match_by: ObsidianWriteMatchBy,
        note_id: str | None = None,
        path: str | None = None,
        project: str | None = None,
        tags: Sequence[str] | str | None = None,
        status: str = ObsidianContextLifecycleStatus.ACTIVE.value,
        source: str = "cli",
        frontmatter: JSONObject | None = None,
        frontmatter_mode: ObsidianFrontmatterMode = ObsidianFrontmatterMode.MERGE,
        idempotency_key: str | None = None,
    ) -> JSONValue:
        """Create one managed note once per request identity without echoing body bytes.

        Args:
            title: Human-readable note title.
            body: Markdown body content without frontmatter fences.
            alexandria_type: Canonical Alexandria note classification.
            match_by: Selector matching mode guarding against collisions.
            note_id: Optional stable note identifier.
            path: Optional vault-relative destination path.
            project: Optional project scope slug.
            tags: Optional tags sequence or comma-separated string.
            status: Initial lifecycle status recorded in frontmatter.
            source: Provenance source label recorded in frontmatter.
            frontmatter: Optional custom frontmatter mapping.
            frontmatter_mode: Frontmatter merge strategy.
            idempotency_key: Optional retry-stable identity key.

        Returns:
            Backend JSON create receipt with ``body`` omitted when echoed.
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
            idempotency_key=idempotency_key,
        )
        response = await self._client.post("/obsidian/notes/create", payload)
        return _strip_write_body_echo(response)

    async def update_note(
        self,
        *,
        match_by: ObsidianWriteMatchBy = ObsidianWriteMatchBy.PATH,
        note_id: str | None = None,
        path: str | None = None,
        expected_content_hash: str | None = None,
        old_text: str | None = None,
        new_text: str | None = None,
        replacements: Sequence[Mapping[str, str]] | None = None,
        title: str | None = None,
        body: str | None = None,
        alexandria_type: AlexandriaNoteType | None = None,
        project: str | None = None,
        tags: Sequence[str] | str | None = None,
        status: str | None = None,
        source: str | None = None,
        frontmatter: JSONObject | None = None,
        frontmatter_mode: ObsidianFrontmatterMode = ObsidianFrontmatterMode.MERGE,
        idempotency_key: str | None = None,
        upsert: bool = False,
    ) -> JSONValue:
        """Apply bounded anchor span patches or perform a full note update/upsert.

        Args:
            match_by: Selector mode for full note updates.
            note_id: Target note identifier when matching by id.
            path: Target vault-relative Markdown path.
            expected_content_hash: Compare-and-swap SHA-256 content hash.
            old_text: Unique body span to replace in place.
            new_text: Replacement text for ``old_text`` (empty string deletes span).
            replacements: Sequence of ``{"old_text", "new_text"}`` patch objects.
            title: Updated title for full-note writes.
            body: Updated Markdown body for full-note writes.
            alexandria_type: Managed note classification for full-note writes.
            project: Optional project scope for full-note writes.
            tags: Optional tags for full-note writes.
            status: Optional lifecycle status for full-note writes.
            source: Optional source label for full-note writes.
            frontmatter: Optional custom frontmatter mapping for full-note writes.
            frontmatter_mode: Frontmatter merge strategy for full-note writes.
            idempotency_key: Optional retry-stable mutation key for full-note writes.
            upsert: Call ``/obsidian/notes/upsert`` when True, else ``/obsidian/notes/update``.

        Returns:
            Backend JSON mutation receipt with ``body`` omitted when echoed.

        Raises:
            ValueError: When patch and full-note flags conflict or required fields are absent.
        """
        if old_text is not None or replacements is not None:
            conflicting = [
                name
                for name, value in (
                    ("title", title),
                    ("body", body),
                    ("alexandria_type", alexandria_type),
                    ("frontmatter", frontmatter),
                    ("tags", tags),
                    ("status", status),
                    ("project", project),
                    ("source", source),
                )
                if value is not None
            ]
            if conflicting:
                joined = ", ".join(conflicting)
                raise ValueError(
                    "Anchor body patch cannot be combined with full-note fields: "
                    f"{joined}"
                )
            if path is None or expected_content_hash is None:
                raise ValueError(
                    "Anchor body patch requires path and expected_content_hash"
                )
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
            response = await self._client.patch(
                "/obsidian/notes/body-patch",
                {
                    "path": path,
                    "expected_content_hash": expected_content_hash,
                    "replacements": spans,
                },
            )
            return _strip_write_body_echo(response)

        if title is None or body is None or alexandria_type is None:
            raise ValueError(
                "Full note update/upsert requires title, body, and alexandria_type"
            )
        endpoint = "/obsidian/notes/upsert" if upsert else "/obsidian/notes/update"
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
            idempotency_key=idempotency_key,
        )
        response = await self._client.post(endpoint, payload)
        return _strip_write_body_echo(response)


class NotesMaintenanceHttpGateway:
    """Call backend Obsidian note repair, safe move-plan, and mutation-outcome endpoints."""

    def __init__(self, client: AlexandriaApiClient) -> None:
        """Initialize NotesMaintenanceHttpGateway with a shared backend API client.

        Args:
            client: Backend HTTP API client.
        """
        self._client = client

    async def repair_note(
        self,
        *,
        path: str,
        expected_content_hash: str,
        replacement_frontmatter: JSONObject | None = None,
        raw_content: str | None = None,
    ) -> JSONValue:
        """Repair frontmatter while preserving body bytes, or replace raw source behind CAS.

        Args:
            path: Vault-relative Markdown path of the note to repair.
            expected_content_hash: Raw-source SHA-256 hash observed before repair.
            replacement_frontmatter: Complete replacement frontmatter mapping.
            raw_content: Full replacement Markdown source for malformed fences.

        Returns:
            Backend JSON repair receipt.

        Raises:
            ValueError: When both or neither of ``replacement_frontmatter`` and ``raw_content`` are set.
        """
        if (replacement_frontmatter is None) == (raw_content is None):
            raise ValueError(
                "Provide exactly one of replacement_frontmatter or raw_content"
            )
        if replacement_frontmatter is not None:
            return await self._client.post(
                "/obsidian/notes/repair-frontmatter",
                {
                    "path": path,
                    "expected_content_hash": expected_content_hash,
                    "replacement_frontmatter": replacement_frontmatter,
                    "preserve_body_bytes": True,
                },
            )
        if raw_content is None:
            raise ValueError(
                "raw_content is required when replacement_frontmatter is omitted"
            )
        response = await self._client.post(
            "/obsidian/notes/repair",
            {
                "path": path,
                "expected_content_hash": expected_content_hash,
                "raw_content": raw_content,
            },
        )
        return _strip_write_body_echo(response)

    async def move_plan(
        self,
        *,
        moves: Sequence[Mapping[str, str]],
        apply: bool = False,
        report_path: str | None = None,
        reindex: bool = True,
        verification_query: str | None = None,
    ) -> JSONValue:
        """Preview a dry-run safe move plan or execute explicit vault note moves.

        Args:
            moves: Explicit ``{"source_path", "destination_path", "reason"}`` descriptors.
            apply: Execute moves and link rewrites when True; dry-run plan when False.
            report_path: Optional vault-relative report output path when applying.
            reindex: Whether to reindex the vault after applying moves.
            verification_query: Optional post-move verification query when applying.

        Returns:
            Backend JSON move plan or applied move receipt.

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

    async def mutation_outcome(
        self,
        *,
        operation: MutationOperationKindOption = MutationOperationKindOption.NOTE_WRITE,
        idempotency_key: str | None = None,
        mutation_id: str | None = None,
    ) -> JSONValue:
        """Resolve one previously attempted fenced mutation outcome before retrying.

        Args:
            operation: Fenced mutation kind that recorded the durable receipt.
            idempotency_key: Idempotency key supplied on the original mutation.
            mutation_id: Direct note-write receipt identifier.

        Returns:
            Backend JSON mutation outcome verdict and evidence.

        Raises:
            ValueError: When selector count is not 1, key is blank, or operation mismatches ``mutation_id``.
        """
        selected = sum((idempotency_key is not None, mutation_id is not None))
        if selected != 1:
            raise ValueError(
                "mutation outcome requires exactly one of idempotency_key or mutation_id"
            )
        if (
            mutation_id is not None
            and operation is not MutationOperationKindOption.NOTE_WRITE
        ):
            raise ValueError("mutation_id lookup only supports note_write")
        payload: JSONObject = {"operation": operation.value}
        if idempotency_key is not None:
            payload["idempotency_key"] = require_nonblank(
                idempotency_key, "idempotency_key"
            )
        if mutation_id is not None:
            payload["mutation_id"] = mutation_id
        return await self._client.post("/obsidian/mutations/outcome", payload)
