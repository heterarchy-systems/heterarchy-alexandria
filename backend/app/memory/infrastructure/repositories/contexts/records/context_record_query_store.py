"""SQL-backed Context record query store."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.domain.entities.context_change_log import ContextDeltaPage
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextRecord,
)
from app.memory.domain.event_enum.context_enums import ContextKind, ContextScope
from app.memory.infrastructure.models.context_models import ContextChunkORM, ContextORM
from app.memory.infrastructure.repositories.contexts.change_log.context_change_log_reader import (
    MAX_CONTEXT_DELTA_ROWS,
    read_context_delta,
)
from app.memory.infrastructure.repositories.contexts.context_session import (
    ContextSession,
)
from app.memory.infrastructure.repositories.contexts.records.filters import (
    filtered_context_statement,
)
from app.memory.infrastructure.repositories.contexts.records.mapping import (
    map_chunk_row,
    map_context_row,
)
from app.shared.exceptions.memory_context_exceptions import (
    MemoryContextNotFoundError,
    MemoryContextValidationError,
)


class ContextRecordQueryStore(ContextSession):
    """Read Context records, chunks, and change deltas from SQL storage."""

    async def get(self, context_id: str) -> ContextRecord | None:
        """Read one Context by identifier.

        Args:
            context_id: Context identifier.

        Returns:
            Context record when present.
        """
        model = await self._session.get(ContextORM, context_id)
        return None if model is None else map_context_row(model)

    async def list_all(
        self,
        limit: int,
        offset: int,
        kind: ContextKind | None = None,
        project: str | None = None,
        scope: ContextScope | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        source_agent: str | None = None,
        tag: str | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        updated_after: datetime | None = None,
        updated_before: datetime | None = None,
        include_archived: bool = False,
    ) -> tuple[list[ContextRecord], int]:
        """List Contexts with repository filters and pagination.

        Args:
            limit: Maximum rows to return.
            offset: Number of rows to skip.
            kind: Optional Context kind filter.
            project: Optional project filter.
            scope: Optional scope filter.
            workspace_id: Optional workspace filter.
            agent_id: Optional agent filter.
            user_id: Optional user filter.
            session_id: Optional session filter.
            source_agent: Optional source-agent filter.
            tag: Optional tag filter.
            created_after: Optional created-at lower bound.
            created_before: Optional created-at upper bound.
            updated_after: Optional updated-at lower bound.
            updated_before: Optional updated-at upper bound.
            include_archived: Whether archived records are included.

        Returns:
            Matching records and total count before pagination.
        """
        statement = filtered_context_statement(
            kind=kind,
            project=project,
            scope=scope,
            workspace_id=workspace_id,
            agent_id=agent_id,
            user_id=user_id,
            session_id=session_id,
            source_agent=source_agent,
            tag=tag,
            created_after=created_after,
            created_before=created_before,
            updated_after=updated_after,
            updated_before=updated_before,
            include_archived=include_archived,
        )
        count = await self._session.scalar(
            select(func.count()).select_from(statement.subquery())
        )
        page = (
            statement.order_by(ContextORM.updated_at.desc()).limit(limit).offset(offset)
        )
        rows = await self._session.execute(page)
        return [map_context_row(row) for row in rows.scalars().all()], (count or 0)

    async def chunks(self, context_id: str) -> list[ContextChunkRecord]:
        """Read ordered chunks for one Context.

        Args:
            context_id: Context identifier.

        Returns:
            Ordered Context chunks.
        """
        rows = await self._session.execute(
            select(ContextChunkORM)
            .where(ContextChunkORM.context_id == context_id)
            .order_by(ContextChunkORM.chunk_index)
        )
        return [map_chunk_row(row) for row in rows.scalars().all()]

    async def context_delta(
        self,
        cursor_token: str | None,
        max_rows: int,
    ) -> ContextDeltaPage:
        """Return one bounded change-log delta page.

        Args:
            cursor_token: Opaque cursor from a previous page, or None for a
                fresh read.
            max_rows: Maximum entries for this page.

        Returns:
            Delta page with sequence-ordered entries and the next cursor.

        Raises:
            ContextChangeCursorInvalidError: When the token is malformed.
            ContextChangeCursorResyncRequiredError: When the token version or
                scope does not match this log.
        """
        if not 1 <= max_rows <= MAX_CONTEXT_DELTA_ROWS:
            raise MemoryContextValidationError(
                f"context_delta max_rows must be between 1 and {MAX_CONTEXT_DELTA_ROWS}"
            )
        return await read_context_delta(
            self._session,
            cursor_token=cursor_token,
            max_rows=max_rows,
        )


async def require_context(
    session: AsyncSession,
    context_id: str,
) -> ContextORM:
    """Return one Context ORM model or raise not-found.

    Args:
        session: Active async database session.
        context_id: Context identifier.

    Returns:
        Matching ORM Context model.
    """
    model = await session.get(ContextORM, context_id)
    if model is None:
        raise MemoryContextNotFoundError(f"Context not found: {context_id}")
    return model
