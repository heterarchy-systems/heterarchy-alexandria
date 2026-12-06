"""Register canonical Obsidian note read, write, anchor-patch, and repair MCP tools."""

from __future__ import annotations

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.obsidian.frontmatter_repair_backend_gateway import (
    alexandria_repair_frontmatter,
)
from app.mcp_server.tools.obsidian.obsidian_backend_gateway import (
    ObsidianNoteReadGateway,
    ObsidianNoteWriteGateway,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianContextLifecycleStatus,
    ObsidianFrontmatterMode,
    ObsidianWriteMatchBy,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_source_schema import (
    ObsidianFrontmatterRepairRequest,
)
from app.shared.types.extra_types import JSONValue


def register_obsidian_note_tools(
    server: MCPServer, api_client: AlexandriaApiClient
) -> None:
    """Register focused Obsidian note read, write, patch, and repair MCP tools.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_read_note")
    async def _tool_read_note(
        note_id: str | None = None,
        path: str | None = None,
        raw: bool = False,
    ) -> JSONValue:
        """Read one Alexandria-managed Obsidian note by id or path (`raw=True` for raw bytes).

        Args:
            note_id: Canonical note identifier, if reading by id.
            path: Vault-relative Markdown path, if reading by path.
            raw: Read exact raw source even when frontmatter fails to parse.

        Returns:
            Parsed note payload, or raw Markdown bytes and hash when ``raw=True``.
        """
        if raw:
            return await ObsidianNoteReadGateway.read_note_raw(
                api_client, note_id, path
            )
        return await ObsidianNoteReadGateway.read_note(api_client, note_id, path)

    @server.tool(name="alexandria_create_note")
    async def _tool_create_note(
        title: str,
        body: str,
        alexandria_type: AlexandriaNoteType,
        match_by: ObsidianWriteMatchBy,
        note_id: str | None = None,
        path: str | None = None,
        project: str | None = None,
        tags: list[str] | str | None = None,
        status: str = ObsidianContextLifecycleStatus.ACTIVE.value,
        source: str = "mcp",
        frontmatter: dict[str, JSONValue] | None = None,
        frontmatter_mode: ObsidianFrontmatterMode = ObsidianFrontmatterMode.MERGE,
        idempotency_key: str | None = None,
    ) -> JSONValue:
        """Create once per request identity without echoing the full body back.

        Args:
            title: Human-readable note title.
            body: Markdown body content without frontmatter fences.
            alexandria_type: Canonical Alexandria note classification.
            match_by: Selector mode (note_id or path) guarding against collisions.
            note_id: Explicit note identifier when matching or assigning by id.
            path: Vault-relative destination path under the Alexandria root.
            project: Optional project scope associated with the note.
            tags: Optional tag list or comma-separated tag string.
            status: Lifecycle status recorded in frontmatter.
            source: Provenance source label recorded in frontmatter.
            frontmatter: Additional custom frontmatter key-value pairs.
            frontmatter_mode: Merge or replace strategy for custom frontmatter.
            idempotency_key: Retry-stable mutation identity.

        Returns:
            Created note receipt with canonical id, path, and content hash.
        """
        return await ObsidianNoteWriteGateway.create_note(
            api_client,
            title,
            body,
            alexandria_type.value,
            match_by.value,
            note_id,
            path,
            project,
            tags,
            status,
            source,
            frontmatter,
            frontmatter_mode.value,
            idempotency_key=idempotency_key,
        )

    @server.tool(name="alexandria_update_note")
    async def _tool_update_note(
        match_by: ObsidianWriteMatchBy = ObsidianWriteMatchBy.PATH,
        note_id: str | None = None,
        path: str | None = None,
        expected_content_hash: str | None = None,
        old_text: str | None = None,
        new_text: str | None = None,
        replacements: list[dict[str, str]] | None = None,
        title: str | None = None,
        body: str | None = None,
        alexandria_type: AlexandriaNoteType | None = None,
        project: str | None = None,
        tags: list[str] | str | None = None,
        status: str | None = None,
        source: str | None = None,
        frontmatter: dict[str, JSONValue] | None = None,
        frontmatter_mode: ObsidianFrontmatterMode = ObsidianFrontmatterMode.MERGE,
        idempotency_key: str | None = None,
        upsert: bool = False,
    ) -> JSONValue:
        """Patch exact body spans (`old_text`/`new_text`) or update/upsert a note by selector.

        Prefer ``old_text`` + ``new_text`` (or ``replacements``) with ``path`` and
        the raw SHA-256 ``expected_content_hash`` for targeted edits without
        resending or echoing full bodies. Pass ``title``, ``body``, and
        ``alexandria_type`` for full-note updates (or ``upsert=True``).

        Args:
            match_by: Exact selector mode (note_id or path) for full note writes.
            note_id: Target note identifier when matching by id.
            path: Target vault-relative Markdown path.
            expected_content_hash: Current content hash required for CAS verification.
            old_text: Single unique body span to replace in place.
            new_text: Replacement text for ``old_text`` (empty string deletes span).
            replacements: Up to 8 ``{"old_text", "new_text"}`` body span patches.
            title: Updated human-readable note title for full note writes.
            body: Updated Markdown body for full note writes.
            alexandria_type: Canonical Alexandria note classification for full writes.
            project: Optional updated project scope.
            tags: Optional updated tag list or comma-separated tag string.
            status: Optional updated lifecycle status.
            source: Optional updated provenance source label.
            frontmatter: Optional custom frontmatter fields to merge or replace.
            frontmatter_mode: Merge or replace strategy for custom frontmatter.
            idempotency_key: Retry-stable mutation identity for full note writes.
            upsert: Create or update when True; update existing only when False.

        Returns:
            Compact mutation receipt with updated content hash and no body echo.
        """
        if old_text is not None or replacements is not None:
            conflicting_fields = [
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
            if conflicting_fields:
                joined = ", ".join(conflicting_fields)
                raise ValueError(
                    "Anchor body patch cannot be combined with full-note fields: "
                    f"{joined}"
                )
            if path is None or expected_content_hash is None:
                raise ValueError(
                    "Anchor body patch requires path and expected_content_hash"
                )
            spans: list[dict[str, str]] = (
                list(replacements) if replacements is not None else []
            )
            if old_text is not None:
                if new_text is None:
                    raise ValueError("new_text is required when old_text is supplied")
                spans.insert(0, {"old_text": old_text, "new_text": new_text})
            return await ObsidianNoteWriteGateway.patch_note_body(
                api_client,
                path=path,
                expected_content_hash=expected_content_hash,
                replacements=spans,
            )
        if title is None or body is None or alexandria_type is None:
            raise ValueError(
                "Full note update/upsert requires title, body, and alexandria_type"
            )
        if upsert:
            return await ObsidianNoteWriteGateway.upsert_note(
                api_client,
                title,
                body,
                alexandria_type.value,
                match_by.value,
                note_id,
                path,
                project,
                tags,
                status,
                source,
                frontmatter,
                frontmatter_mode.value,
                expected_content_hash,
                idempotency_key=idempotency_key,
            )
        return await ObsidianNoteWriteGateway.update_note(
            api_client,
            title,
            body,
            alexandria_type.value,
            match_by.value,
            note_id,
            path,
            project,
            tags,
            status,
            source,
            frontmatter,
            frontmatter_mode.value,
            expected_content_hash,
            idempotency_key=idempotency_key,
        )

    @server.tool(name="alexandria_repair_note")
    async def _tool_repair_note(
        path: str,
        expected_content_hash: str,
        replacement_frontmatter: dict[str, JSONValue] | None = None,
        raw_content: str | None = None,
    ) -> JSONValue:
        """Repair frontmatter only (preserving body bytes) or full raw source behind CAS.

        Supply ``replacement_frontmatter`` when only frontmatter needs repair so
        body bytes survive untouched; supply ``raw_content`` (from
        ``alexandria_read_note(raw=True)``) only when frontmatter fences are broken.

        Args:
            path: Vault-relative Markdown path of the note to repair.
            expected_content_hash: Raw-source SHA-256 hash from raw read.
            replacement_frontmatter: Replacement frontmatter mapping preserving body bytes.
            raw_content: Full replacement Markdown source for unparseable fences.

        Returns:
            Repair receipt with before/after hash and index status evidence.
        """
        if (replacement_frontmatter is None) == (raw_content is None):
            raise ValueError(
                "Provide exactly one of replacement_frontmatter or raw_content"
            )
        if replacement_frontmatter is not None:
            result = await alexandria_repair_frontmatter(
                api_client,
                ObsidianFrontmatterRepairRequest(
                    path=path,
                    expected_content_hash=expected_content_hash,
                    replacement_frontmatter=replacement_frontmatter,
                    preserve_body_bytes=True,
                ),
            )
            return result.model_dump(mode="json")
        if raw_content is None:
            raise ValueError(
                "raw_content is required when replacement_frontmatter is omitted"
            )
        return await ObsidianNoteWriteGateway.repair_note_raw(
            api_client,
            path,
            expected_content_hash,
            raw_content,
        )
