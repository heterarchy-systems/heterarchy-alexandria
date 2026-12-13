"""Public capability contracts for the Obsidian index."""

from app.obsidian.domain.repositories.index.obsidian_index_compilation_repository import (
    IObsidianIndexCompilationRepository,
    ObsidianIncrementalDocumentState,
    ObsidianStoredEdgeMetadata,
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

from .obsidian_index_repositories import ObsidianIndexRepositories

__all__ = [
    "IObsidianIndexCompilationRepository",
    "IObsidianIndexErrorRepository",
    "IObsidianIndexNoteRepository",
    "IObsidianIndexSearchRepository",
    "IObsidianIndexStateRepository",
    "IObsidianIndexWriteRepository",
    "ObsidianIncrementalDocumentState",
    "ObsidianIndexRepositories",
    "ObsidianStoredEdgeMetadata",
]
