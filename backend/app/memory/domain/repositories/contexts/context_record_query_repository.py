"""Read persistence port for Context change-log deltas."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.memory.domain.entities.context_change_log import ContextDeltaPage


class IContextRecordQueryRepository(ABC):
    """Read the Context change log."""

    @abstractmethod
    async def context_delta(
        self,
        cursor_token: str | None,
        max_rows: int,
    ) -> ContextDeltaPage:
        """Return one bounded, sequence-ordered change-log delta page.

        Reads never write to the change log. The single global sequence makes
        duplicate sequences across caller scopes impossible; caller scope
        identity travels in the cursor token and is validated on decode.

        Args:
            cursor_token: Opaque cursor from a previous page, or None to start
                a fresh read from the beginning of the log.
            max_rows: Maximum entries for this page.

        Returns:
            Delta page with sequence-ordered entries and the next cursor.
        """
