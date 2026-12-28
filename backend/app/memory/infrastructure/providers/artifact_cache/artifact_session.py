"""Compose one scoped descriptor owner with its artifact-cache collaborators."""

from __future__ import annotations

from pathlib import Path

from app.memory.infrastructure.providers.artifact_cache.artifact_publication import (
    ArtifactPublisher,
)
from app.memory.infrastructure.providers.artifact_cache.artifact_reference import (
    ArtifactReferenceStore,
)
from app.memory.infrastructure.providers.artifact_cache.artifact_snapshot import (
    ArtifactSnapshotReader,
)
from app.memory.infrastructure.providers.artifact_cache.trusted_directory import (
    CacheMutationLock,
    TrustedModelDirectory,
)


class ArtifactCache:
    """Hold one root descriptor owner and its cache-specific collaborators."""

    def __init__(self, root: Path) -> None:
        """Compose all cache operations around one trusted directory owner.

        Args:
            root: Absolute configured cache root path.

        Raises:
            ArtifactCacheError: The cache root path is invalid or cannot be opened.
        """
        directory = TrustedModelDirectory(root)
        try:
            self.directory = directory
            self.references = ArtifactReferenceStore(directory)
            self.reader = ArtifactSnapshotReader(directory, self.references)
            self.publisher = ArtifactPublisher(directory, self.reader)
            self.mutation_lock = CacheMutationLock(directory)
        except BaseException as error:
            directory.__exit__(type(error), error, error.__traceback__)
            raise

    def __enter__(self) -> ArtifactCache:
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.directory.__exit__(exc_type, exc_value, traceback)
