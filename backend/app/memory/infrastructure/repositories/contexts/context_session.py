"""Session ownership shared by the SQL Context stores."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession


class ContextSession:
    """Bind Context storage operations to the caller's transaction."""

    def __init__(self, session: AsyncSession) -> None:
        """Use the supplied session for all reads and writes.

        Args:
            session: Caller-owned async database session.
        """
        self._session = session
