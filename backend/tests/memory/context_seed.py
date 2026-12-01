"""Test helper for seeding legacy SQL Context rows read by the list lane."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.event_enum.context_enums import (
    ContextContentFormat,
    ContextImportance,
    ContextKind,
    ContextScope,
    ContextSourceType,
    ContextStorageStatus,
)
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.memory.infrastructure.models.context_models import ContextORM
from app.memory.infrastructure.repositories.contexts.records.mapping import (
    map_context_row,
)
from app.shared.types.types_convert_utils import now_utc


async def seed_context(
    session: AsyncSession,
    *,
    kind: ContextKind = ContextKind.HANDOFF,
    title: str = "Seeded handoff",
    summary: str = "Seeded context for retrieval tests.",
    content: str,
    project: str | None = None,
    scope: ContextScope | None = None,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    session_id: str | None = None,
    visibility: ContextScope | None = None,
    source_agent: str = "Hermes",
    source_type: ContextSourceType = ContextSourceType.AGENT,
    importance: ContextImportance = ContextImportance.MEDIUM,
    tags: list[str] | None = None,
    status: ContextStorageStatus = ContextStorageStatus.SAVED,
    quality_score: int = 100,
    warnings: list[str] | None = None,
    restore_prompt: str | None = None,
    context_metadata: ContextMetadataPayload | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> ContextRecord:
    """Seed one legacy SQL context row for the SQL list lane.

    Args:
        session: Active test database session.
        content: Markdown content stored on the row.

    Returns:
        Seeded context read model.
    """
    now = now_utc()
    resolved_scope = (
        ContextScope.PROJECT
        if scope is None and project is not None
        else ContextScope.GLOBAL
        if scope is None
        else scope
    )
    resolved_visibility = resolved_scope if visibility is None else visibility
    model = ContextORM(
        kind=kind.value,
        title=title,
        summary=summary,
        content=content,
        content_format=ContextContentFormat.MARKDOWN.value,
        project=project,
        scope=resolved_scope.value,
        workspace_id=workspace_id,
        agent_id=agent_id,
        user_id=user_id,
        session_id=session_id,
        visibility=resolved_visibility.value,
        source_agent=source_agent,
        source_type=source_type.value,
        importance=importance.value,
        tags=[] if tags is None else tags,
        status=status.value,
        quality_score=quality_score,
        warnings=[] if warnings is None else warnings,
        restore_prompt=restore_prompt,
        context_metadata={} if context_metadata is None else context_metadata,
        created_at=now if created_at is None else created_at,
        updated_at=now if updated_at is None else updated_at,
        expires_at=None,
        access_count=0,
        is_archived=False,
    )
    session.add(model)
    await session.flush()

    return map_context_row(model)
