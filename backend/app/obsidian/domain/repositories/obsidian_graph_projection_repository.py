"""Repository port for the rebuildable Obsidian graph projection."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphContextEvidence,
    ObsidianGraphProjection,
    ObsidianGraphProjectionIssueCount,
    ObsidianGraphProjectionState,
    ObsidianGraphRelatedNote,
)


class IObsidianGraphProjectionWriter(ABC):
    """Publish application-owned projection rebuilds."""

    @abstractmethod
    async def publish_rebuild(
        self,
        *,
        run_id: str,
        projection_version: int,
        projection: ObsidianGraphProjection,
        issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = (),
        issue_details: tuple[ObsidianGraphIssueDetail, ...] = (),
    ) -> None:
        """Atomically publish a complete projection run and cached diagnostics.

        Args:
            run_id: Stable nonblank application-owned run id.
            projection_version: Positive projection contract version being activated.
            projection: Complete healthy graph projection snapshot.
            issue_counts: Counted non-fatal diagnostics for the activated run.
            issue_details: Sorted edge-level diagnostic details for the activated run.
        """


class IObsidianGraphProjectionReader(ABC):
    """Inspect the published graph projection through bounded reads."""

    @abstractmethod
    async def state(self) -> ObsidianGraphProjectionState:
        """Return active projection state and metadata.

        Returns:
            Active projection state, or explicit never-built state.
        """

    @abstractmethod
    async def related_notes(
        self,
        note_id: str,
        limit: int,
    ) -> tuple[ObsidianGraphRelatedNote, ...]:
        """Return stable ranked one-hop relations from the active projection.

        Args:
            note_id: Stable note id whose neighbors should be expanded.
            limit: Maximum number of related notes to return.

        Returns:
            Ranked active-projection relations.
        """

    @abstractmethod
    async def context_evidence(
        self,
        note_ids: tuple[str, ...],
    ) -> tuple[ObsidianGraphContextEvidence, ...]:
        """Return active-run edges limited to the recalled context ids.

        Args:
            note_ids: Recalled context ids allowed to appear in evidence.

        Returns:
            Active-run evidence whose endpoints are both allowed.
        """

    async def snapshot(self) -> ObsidianGraphProjection:
        """Return the active projection for graph consumers.

        Returns:
            Current active nodes and edges ordered by stable identity.
        """
        return (await self.state()).projection

    @abstractmethod
    async def neighborhood_snapshot(
        self,
        seed_note_ids: tuple[str, ...],
        max_depth: int,
        extra_note_ids: tuple[str, ...] = (),
    ) -> ObsidianGraphProjection:
        """Return the bounded undirected k-hop subgraph around seed note ids.

        Args:
            seed_note_ids: Starting note identities for bounded BFS expansion.
            max_depth: Maximum undirected hop distance from seed notes.
            extra_note_ids: Additional note identities always included in the subgraph.

        Returns:
            Induced active subgraph over visited neighborhood and extra notes.
        """

    @abstractmethod
    async def issue_details(
        self,
    ) -> tuple[str | None, tuple[ObsidianGraphIssueDetail, ...]]:
        """Return the active projection run id and cached edge-level issue details.

        Returns:
            Pair of active projection run id and sorted cached issue details.
        """


@dataclass(frozen=True, slots=True)
class ObsidianGraphProjectionRepositories:
    """Reader and writer sharing one application-lifetime published projection."""

    reader: IObsidianGraphProjectionReader
    writer: IObsidianGraphProjectionWriter
