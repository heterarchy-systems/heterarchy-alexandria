"""Compose transactional Obsidian index capabilities over one supplied session."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.repositories.index.obsidian_index_repositories import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.repositories.obsidian_index_error_store import (
    ObsidianIndexErrorStore,
)
from app.obsidian.infrastructure.repositories.obsidian_index_write_store import (
    ObsidianIndexChangeRecorder,
    ObsidianIndexWriteStore,
)
from app.obsidian.infrastructure.repositories.reading.obsidian_index_compilation_store import (
    ObsidianIndexCompilationStore,
)
from app.obsidian.infrastructure.repositories.reading.obsidian_index_note_store import (
    ObsidianIndexNoteStore,
)
from app.obsidian.infrastructure.repositories.reading.obsidian_index_search_store import (
    ObsidianIndexSearchStore,
)
from app.obsidian.infrastructure.repositories.reading.obsidian_index_state_store import (
    ObsidianIndexStateStore,
)


def create_obsidian_index_repositories(
    session: AsyncSession,
    context_change_recorder: ObsidianIndexChangeRecorder | None = None,
) -> ObsidianIndexRepositories:
    """Bind actual index capabilities to the caller's active transaction session.

    Args:
        session: Caller-owned session shared by all index persistence operations.
        context_change_recorder: Optional observer within the note-write savepoint.

    Returns:
        Lookup, search, state, compilation, mutation and error persistence owners.
    """
    return ObsidianIndexRepositories(
        notes=ObsidianIndexNoteStore(session=session),
        search=ObsidianIndexSearchStore(session=session),
        state=ObsidianIndexStateStore(session=session),
        compilation=ObsidianIndexCompilationStore(session=session),
        writes=ObsidianIndexWriteStore(
            session=session,
            context_change_recorder=context_change_recorder,
        ),
        errors=ObsidianIndexErrorStore(session=session),
    )
