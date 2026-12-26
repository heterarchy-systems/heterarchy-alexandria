"""Read one bounded indexed-project decision freshness predicate."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.event_enum.context_enums import ContextKind, ContextScope
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    _default_recall_visibility_conditions,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM


class SqlAlchemyMemoryCompactFreshnessReader:
    """Probe later decisions without loading bodies or enumerating the Vault."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __call__(self, compact: MemoryCompact) -> str | None:
        """A metadata rebuild alone must not invalidate a reviewed handoff."""
        if compact.project is None:
            return None
        referenced = {
            note_id
            for ref in compact.source_refs
            if (note_id := ref.obsidian_note_id) is not None
        }
        fm = ObsidianFileORM.frontmatter_json
        candidates = select(ObsidianFileORM.note_id).where(
            *_default_recall_visibility_conditions(),
            ObsidianFileORM.alexandria_type == AlexandriaNoteType.CONTEXT.value,
            ObsidianFileORM.recall_scope == ContextScope.PROJECT.value,
            ObsidianFileORM.recall_project == compact.project,
            ObsidianFileORM.recall_workspace_id.is_(None),
            ObsidianFileORM.modified_at > compact.covered_to,
            func.upper(func.coalesce(fm["visibility"].as_string(), "PROJECT")).in_(
                ("GLOBAL", "PROJECT")
            ),
            fm["superseded_by_context_id"].as_string().is_(None),
            or_(
                func.upper(fm["context_kind"].as_string())
                == ContextKind.DECISION.value,
                func.lower(fm["report_family"].as_string()) == "decision",
            ),
        )
        if referenced:
            candidates = candidates.where(ObsidianFileORM.note_id.not_in(referenced))
        try:
            changed = await self._session.scalar(select(candidates.exists()))
        except OSError, SQLAlchemyError:
            return "project_freshness_unavailable"
        return "project_decision_after_coverage" if changed else None
