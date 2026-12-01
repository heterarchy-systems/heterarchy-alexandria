"""SQL-backed Context change-log delta store."""

from __future__ import annotations

from app.memory.domain.entities.context_change_log import ContextDeltaPage
from app.memory.domain.repositories.contexts.context_record_query_repository import (
    IContextRecordQueryRepository,
)
from app.memory.infrastructure.repositories.contexts.change_log.context_change_log_reader import (
    MAX_CONTEXT_DELTA_ROWS,
    read_context_delta,
)
from app.memory.infrastructure.repositories.contexts.context_session import (
    ContextSession,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError


class ContextRecordQueryStore(ContextSession, IContextRecordQueryRepository):
    """Read Context change-log deltas."""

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
