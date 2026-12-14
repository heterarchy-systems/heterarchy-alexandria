"""Read port for rows used to rebuild an Obsidian graph projection."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TypedDict


class ObsidianGraphProjectionSourceNote(TypedDict):
    """Lightweight wire-ready note row for deterministic graph projection compute."""

    note_id: str
    relative_path: str
    alexandria_type: str
    title: str
    status: str
    project: str | None
    aliases: list[str]
    index_status: str


class ObsidianGraphProjectionSourceEdge(TypedDict):
    """Lightweight wire-ready edge row for deterministic graph projection compute."""

    edge_id: str
    source_note_id: str
    source_path: str
    target_note_id: str | None
    target_path: str
    relation: str
    confidence: float
    source_kind: str


class IObsidianGraphProjectionSourceRepository(ABC):
    """Read lightweight note and edge rows from the rebuildable Obsidian index."""

    @abstractmethod
    async def list_projection_notes(
        self,
    ) -> tuple[ObsidianGraphProjectionSourceNote, ...]:
        """Return all indexed-note rows considered by projection building.

        Returns:
            Lightweight note rows from the rebuildable index.
        """

    @abstractmethod
    async def list_projection_edges(
        self,
    ) -> tuple[ObsidianGraphProjectionSourceEdge, ...]:
        """Return all cached graph-edge rows considered by projection building.

        Returns:
            Lightweight edge rows derived from canonical Markdown.
        """
