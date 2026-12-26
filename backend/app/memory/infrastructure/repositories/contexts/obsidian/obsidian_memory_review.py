"""Bounded shared-project metadata for read-only memory review."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.contexts.records.project_memory_review import ReviewPage
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    ContextScope,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    obsidian_file_metadata_load_only,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    _recall_visibility_conditions,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ContextPublicationField,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    note_from_model,
)


class ObsidianMemoryReview:
    """Review just the page and its duplicate families without fetching note bodies."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __call__(self, project: str, after: str | None, limit: int) -> ReviewPage:
        """Read the page and its representatives in a single PostgreSQL snapshot."""
        file = ObsidianFileORM
        fm = file.frontmatter_json
        allowed = (
            *ContextRecallLifecycleStatus.default_recall_values(),
            ContextRecallLifecycleStatus.SUPERSEDED,
        )
        first = func.min(file.note_id).over(
            partition_by=(
                file.content_hash,
                file.recall_status,
                fm["visibility"].as_string(),
                *(fm[field.value].as_string() for field in ContextPublicationField),
            )
        )
        eligible = (
            *_recall_visibility_conditions(allowed),
            file.alexandria_type == AlexandriaNoteType.CONTEXT.value,
            file.recall_scope == ContextScope.PROJECT.value,
            file.recall_project == project,
            file.recall_workspace_id.is_(None),
            file.recall_user_id.is_(None),
            file.recall_session_id.is_(None),
            file.recall_agent_id.is_(None),
            func.upper(func.coalesce(fm["visibility"].as_string(), "PROJECT")).in_(
                ("GLOBAL", "PROJECT")
            ),
        )
        statement = select(file.note_id, file.content_hash).where(*eligible)
        if after is not None:
            statement = statement.where(file.note_id > after)
        window = statement.order_by(file.note_id).limit(limit + 1).cte("selected_page")
        # Earlier IDs can still own the same content on a different page.
        families = (
            select(file.note_id, first.label("representative"))
            .where(*eligible, file.content_hash.in_(select(window.c.content_hash)))
            .subquery()
        )
        page = (
            select(families)
            .join(window, window.c.note_id == families.c.note_id)
            .cte("review_page")
        )
        ids = select(page.c.note_id).union(select(page.c.representative))
        rows = (
            await self._session.execute(
                select(file, page.c.representative)
                .outerjoin(page, page.c.note_id == file.note_id)
                .options(obsidian_file_metadata_load_only())
                .where(file.note_id.in_(ids))
                .order_by(file.note_id)
            )
        ).all()
        members = [
            (note.note_id, primary) for note, primary in rows if primary is not None
        ]
        keys = {key for pair in members[:limit] for key in pair}
        return ReviewPage(
            members=tuple(members[:limit]),
            notes=tuple(
                note_from_model(note, include_body=False)
                for note, _ in rows
                if note.note_id in keys
            ),
            next_after=members[limit - 1][0] if len(members) > limit else None,
        )
