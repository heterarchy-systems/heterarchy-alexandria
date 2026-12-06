"""Test helper that seeds canonical Obsidian Contexts through the real write path."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.integration.obsidian_context_read_mapper import (
    OBSIDIAN_CONTEXT_ID_PREFIX,
)
from app.memory.domain.event_enum.context_enums import ContextKind, ContextScope
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import create_obsidian_runtime
from app.shared.types.extra_types import JSONObject


async def seed_obsidian_context(
    session: AsyncSession,
    vault_path: str | Path,
    *,
    note_id: str,
    title: str,
    body: str,
    project: str | None = None,
    scope: ContextScope | None = None,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    session_id: str | None = None,
    kind: ContextKind | None = None,
    tags: Sequence[str] = (),
    status: str = "active",
    alexandria_root: str = "Alexandria",
    extra_frontmatter: JSONObject | None = None,
) -> str:
    """Save and index one canonical Context note, then commit it.

    Args:
        session: Active test database session.
        vault_path: Vault root receiving the Markdown source.
        note_id: Stable canonical note identifier.
        title: Note title.
        body: Markdown body.
        project: Optional project.
        scope: Recall scope; PROJECT when a project is given, otherwise GLOBAL.
        workspace_id: Optional workspace identity.
        agent_id: Optional agent identity.
        user_id: Optional user identity.
        session_id: Optional session identity.
        kind: Optional Context kind.
        tags: Optional note tags.
        status: Canonical lifecycle status of the note.
        alexandria_root: Alexandria folder inside the vault.

    Returns:
        Source-qualified Context identifier.
    """
    resolved_scope = scope or (
        ContextScope.PROJECT if project is not None else ContextScope.GLOBAL
    )
    identity: dict[str, str | None] = {
        "workspace_id": workspace_id,
        "agent_id": agent_id,
        "user_id": user_id,
        "session_id": session_id,
        "context_kind": None if kind is None else kind.value,
    }
    frontmatter: JSONObject = {"scope": resolved_scope.value}
    frontmatter.update({key: value for key, value in identity.items() if value})
    if extra_frontmatter is not None:
        frontmatter.update(extra_frontmatter)
    runtime = create_obsidian_runtime(
        repository=create_obsidian_index_repositories(session=session),
        vault_path=str(vault_path),
        alexandria_root=alexandria_root,
    )
    await runtime.notes.save_note(
        ObsidianSaveNote(
            title=title,
            body=body,
            alexandria_type=AlexandriaNoteType.CONTEXT,
            note_id=note_id,
            tags=tuple(tags),
            status=status,
            project=project,
            frontmatter=frontmatter,
        )
    )
    await session.commit()
    return f"{OBSIDIAN_CONTEXT_ID_PREFIX}{note_id}"


def create_canonical_context_over_http(
    client: TestClient,
    *,
    title: str,
    body: str,
    project: str,
    scope: ContextScope = ContextScope.PROJECT,
    user_id: str | None = None,
    note_id: str | None = None,
) -> str:
    """Create and index one canonical Context through the Obsidian create API.

    Args:
        client: Test client bound to the application under test.
        title: Note title.
        body: Markdown body.
        project: Project identity.
        scope: Recall scope.
        user_id: Optional user identity for USER scope.
        note_id: Optional deterministic canonical note identifier.

    Returns:
        Source-qualified Context identifier.
    """
    resolved_note_id = str(uuid4()) if note_id is None else note_id
    frontmatter: JSONObject = {"scope": scope.value}
    if user_id is not None:
        frontmatter["user_id"] = user_id
    response = client.post(
        "/obsidian/notes/create",
        json={
            "title": title,
            "body": body,
            "alexandria_type": "context",
            "id": resolved_note_id,
            "match_by": "note_id",
            "status": "active",
            "project": project,
            "frontmatter": frontmatter,
        },
    )
    assert response.status_code == 201, response.text
    return f"{OBSIDIAN_CONTEXT_ID_PREFIX}{resolved_note_id}"


def read_change_log(
    client: TestClient, cursor: str | None = None
) -> tuple[list[dict[str, object]], str]:
    """Drain the Context change log from a cursor to its current head.

    Args:
        client: Test client bound to the application under test.
        cursor: Opaque cursor to resume from, or None for the log start.

    Returns:
        Every entry after the cursor and the cursor at the drained head.
    """
    entries: list[dict[str, object]] = []
    while True:
        params = {"max_rows": "64"}
        if cursor is not None:
            params["cursor_token"] = cursor
        page = client.get("/memory/contexts/retrieval/changes", params=params).json()
        entries.extend(page["entries"])
        cursor = str(page["next_cursor"])
        if not page["has_more"]:
            return entries, cursor
