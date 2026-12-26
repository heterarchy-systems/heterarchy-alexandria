"""Test helper that seeds canonical Obsidian Contexts through the real write path."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession
from tests.contract_builder import build
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.memory.application.integration.obsidian_context_read_mapper import (
    OBSIDIAN_CONTEXT_ID_PREFIX,
)
from app.memory.domain.event_enum.context_enums import ContextKind, ContextScope
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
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
    relative_path: str | None = None,
    extra_frontmatter: JSONObject | None = None,
) -> str:
    """Save and index one canonical Context note, then commit it.

    Args:
        scope: Recall scope; PROJECT when a project is given, otherwise GLOBAL.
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
    runtime = create_test_obsidian_runtime(
        repository=create_obsidian_index_repositories(session=session),
        vault_path=str(vault_path),
        alexandria_root=alexandria_root,
    )
    await save_note(
        runtime.notes,
        build(
            ObsidianSaveNote,
            title=title,
            body=body,
            alexandria_type=AlexandriaNoteType.CONTEXT,
            note_id=note_id,
            relative_path=relative_path,
            tags=tuple(tags),
            status=status,
            project=project,
            frontmatter=frontmatter,
        ),
    )
    await session.commit()
    return f"{OBSIDIAN_CONTEXT_ID_PREFIX}{note_id}"
