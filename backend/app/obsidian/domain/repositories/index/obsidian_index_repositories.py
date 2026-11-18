"""Related index capabilities sharing the caller's transaction context."""

from dataclasses import dataclass

from app.obsidian.domain.repositories.index.obsidian_index_compilation_repository import (
    IObsidianIndexCompilationRepository,
)
from app.obsidian.domain.repositories.index.obsidian_index_error_repository import (
    IObsidianIndexErrorRepository,
)
from app.obsidian.domain.repositories.index.obsidian_index_note_repository import (
    IObsidianIndexNoteRepository,
)
from app.obsidian.domain.repositories.index.obsidian_index_search_repository import (
    IObsidianIndexSearchRepository,
)
from app.obsidian.domain.repositories.index.obsidian_index_state_repository import (
    IObsidianIndexStateRepository,
)
from app.obsidian.domain.repositories.index.obsidian_index_write_repository import (
    IObsidianIndexWriteRepository,
)


@dataclass(frozen=True, slots=True)
class ObsidianIndexRepositories:
    """Actual persistence owners sharing one supplied database session."""

    notes: IObsidianIndexNoteRepository
    search: IObsidianIndexSearchRepository
    state: IObsidianIndexStateRepository
    compilation: IObsidianIndexCompilationRepository
    writes: IObsidianIndexWriteRepository
    errors: IObsidianIndexErrorRepository
