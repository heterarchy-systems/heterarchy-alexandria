"""PostgreSQL-backed active Obsidian graph projection repository."""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from app.obsidian.application.graph.projection.obsidian_graph_projection_source_builder import (
    ObsidianGraphProjectionSourceBuilder,
)
from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphContextEvidence,
    ObsidianGraphProjection,
    ObsidianGraphProjectionEdge,
    ObsidianGraphProjectionIssue,
    ObsidianGraphProjectionIssueCount,
    ObsidianGraphProjectionNode,
    ObsidianGraphProjectionState,
    ObsidianGraphRelatedNote,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
    IObsidianGraphProjectionWriter,
    ObsidianGraphProjectionRepositories,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_reads import (
    context_evidence,
    related_notes,
)
from app.obsidian.infrastructure.graph.sqlalchemy_obsidian_graph_projection_source import (
    SqlAlchemyObsidianGraphProjectionSource,
)
from app.shared.infrastructure.critical_task import run_critical_sync
from app.shared.infrastructure.database import Database

_PROJECTION_VERSION = 1


@dataclass(frozen=True, slots=True)
class _IndexedGraphProjection:
    """Immutable adjacency index paired with one published graph projection."""

    nodes_by_id: Mapping[str, ObsidianGraphProjectionNode]
    incident_edges_by_id: Mapping[str, tuple[ObsidianGraphProjectionEdge, ...]]

    @classmethod
    def from_projection(
        cls,
        projection: ObsidianGraphProjection,
    ) -> _IndexedGraphProjection:
        """Build an immutable adjacency index over valid projected edges."""
        nodes_by_id = {node.note_id: node for node in projection.nodes}
        incident: dict[str, list[ObsidianGraphProjectionEdge]] = {}
        for edge in projection.edges:
            target_id = edge.target_note_id
            if (
                target_id is None
                or edge.source_note_id not in nodes_by_id
                or target_id not in nodes_by_id
            ):
                continue
            incident.setdefault(edge.source_note_id, []).append(edge)
            if target_id != edge.source_note_id:
                incident.setdefault(target_id, []).append(edge)
        return cls(
            nodes_by_id=MappingProxyType(nodes_by_id),
            incident_edges_by_id=MappingProxyType(
                {note_id: tuple(edges) for note_id, edges in incident.items()}
            ),
        )

    def induced_subgraph(
        self,
        note_ids: tuple[str, ...],
    ) -> ObsidianGraphProjection:
        """Return the exact induced subgraph over the requested note identities."""
        allowed = frozenset(note_ids)
        nodes = tuple(
            sorted(
                (
                    node
                    for nid in dict.fromkeys(note_ids)
                    if (node := self.nodes_by_id.get(nid)) is not None
                ),
                key=lambda item: item.note_id,
            )
        )
        seen_edges: dict[int, ObsidianGraphProjectionEdge] = {}
        for node in nodes:
            for edge in self.incident_edges_by_id.get(node.note_id, ()):
                if edge.source_note_id in allowed and edge.target_note_id in allowed:
                    seen_edges.setdefault(id(edge), edge)
        edges = tuple(sorted(seen_edges.values(), key=lambda item: item.edge_id))
        return ObsidianGraphProjection(nodes=nodes, edges=edges)

    def ego_subgraph(self, note_id: str) -> ObsidianGraphProjection:
        """Return the exact 1-hop ego subgraph around one note identity."""
        if note_id not in self.nodes_by_id:
            return ObsidianGraphProjection()
        incident = self.incident_edges_by_id.get(note_id, ())
        node_ids: set[str] = {note_id}
        seen_edges: dict[int, ObsidianGraphProjectionEdge] = {}
        for edge in incident:
            target_id = edge.target_note_id
            if target_id is None:
                continue
            seen_edges.setdefault(id(edge), edge)
            node_ids.add(edge.source_note_id)
            node_ids.add(target_id)
        nodes = tuple(
            sorted(
                (self.nodes_by_id[nid] for nid in node_ids if nid in self.nodes_by_id),
                key=lambda item: item.note_id,
            )
        )
        edges = tuple(sorted(seen_edges.values(), key=lambda item: item.edge_id))
        return ObsidianGraphProjection(nodes=nodes, edges=edges)

    def neighborhood_subgraph(
        self,
        seed_note_ids: tuple[str, ...],
        max_depth: int,
        extra_note_ids: tuple[str, ...] = (),
    ) -> ObsidianGraphProjection:
        """Return the bounded undirected k-hop subgraph around seed note ids.

        Args:
            seed_note_ids: Seed note identities starting at hop depth zero.
            max_depth: Maximum undirected hop distance to expand.
            extra_note_ids: Additional note identities always included in the node set.

        Returns:
            Induced subgraph over visited neighborhood and extra note identities.
        """
        bounded_depth = max(0, max_depth)
        visited: set[str] = set()
        queue: deque[tuple[str, int]] = deque()
        for seed in dict.fromkeys(seed_note_ids):
            if seed in self.nodes_by_id and seed not in visited:
                visited.add(seed)
                queue.append((seed, 0))
        while queue:
            current, depth = queue.popleft()
            if depth >= bounded_depth:
                continue
            next_depth = depth + 1
            for edge in self.incident_edges_by_id.get(current, ()):
                for endpoint in (edge.source_note_id, edge.target_note_id):
                    if (
                        endpoint is not None
                        and endpoint in self.nodes_by_id
                        and endpoint not in visited
                    ):
                        visited.add(endpoint)
                        queue.append((endpoint, next_depth))
        for note_id in extra_note_ids:
            if note_id in self.nodes_by_id:
                visited.add(note_id)
        return self.induced_subgraph(tuple(visited))


@dataclass(frozen=True, slots=True)
class _PublishedSnapshot:
    """Published projection state atomically paired with adjacency and issue cache."""

    state: ObsidianGraphProjectionState
    indexed: _IndexedGraphProjection
    issue_details: tuple[ObsidianGraphIssueDetail, ...] = ()


class _PublishedGraphProjectionState:
    """Own singleflight cold loading and whole-state publication."""

    def __init__(
        self,
        database: Database,
        compute_provider: IObsidianGraphProjectionComputeProvider,
        batch_size: int = 500,
    ) -> None:
        """Own cold loading and publication for the paired capabilities.

        Args:
            database: Application-owned database supplying scoped sessions.
            compute_provider: Rust-backed projection builder.
            batch_size: Maximum source rows per projection batch.
        """
        if batch_size <= 0:
            raise ValueError("batch_size must be greater than zero")
        self._database = database
        self._compute_provider = compute_provider
        self._batch_size = batch_size
        self._snapshot: _PublishedSnapshot | None = None
        self._cold_load_lock = asyncio.Lock()

    async def ensure_snapshot(self) -> _PublishedSnapshot:
        """Load once while preserving a concurrently published rebuild.

        Returns:
            The active state and adjacency index after the PostgreSQL session closes.
        """
        snapshot = self._snapshot
        if snapshot is not None:
            return snapshot
        async with self._cold_load_lock:
            snapshot = self._snapshot
            if snapshot is not None:
                return snapshot
            session_factory = self._database.session_factory()
            async with session_factory() as session:
                builder = ObsidianGraphProjectionSourceBuilder(
                    source=SqlAlchemyObsidianGraphProjectionSource(session),
                    compute_provider=self._compute_provider,
                    batch_size=self._batch_size,
                )
                built = await builder.build()
            run_id = "postgresql-current"
            state = ObsidianGraphProjectionState(
                initialized=True,
                run_id=run_id,
                projection_version=_PROJECTION_VERSION,
                projection=built.projection,
                issue_total=len(built.issues),
                issue_counts=_issue_counts(built.issues),
            )
            active_snapshot = self._snapshot
            if active_snapshot is not None:
                return active_snapshot
            loaded = _PublishedSnapshot(
                state=state,
                indexed=_IndexedGraphProjection.from_projection(state.projection),
                issue_details=_stamp_issue_details(built.issue_details, run_id=run_id),
            )
            self._snapshot = loaded
            return loaded

    async def ensure_state(self) -> ObsidianGraphProjectionState:
        """Return the active published projection state."""
        return (await self.ensure_snapshot()).state

    def publish(
        self,
        state: ObsidianGraphProjectionState,
        issue_details: tuple[ObsidianGraphIssueDetail, ...] = (),
    ) -> None:
        """Replace the active state and cached diagnostics without yielding.

        Args:
            state: Complete state ready for readers.
            issue_details: Edge-level diagnostic details for the published run.
        """
        self._snapshot = _PublishedSnapshot(
            state=state,
            indexed=_IndexedGraphProjection.from_projection(state.projection),
            issue_details=_stamp_issue_details(issue_details, run_id=state.run_id),
        )


class PostgreSqlObsidianGraphProjectionReader(IObsidianGraphProjectionReader):
    """Read one stable published projection through Rust compute."""

    def __init__(self, published: _PublishedGraphProjectionState) -> None:
        """Bind reads to the paired writer's published state.

        Args:
            published: Application-lifetime active-state owner.
        """
        self._published = published

    async def state(self) -> ObsidianGraphProjectionState:
        """Return a defensive copy of the active run and projection.

        Returns:
            Published run metadata and stable node/edge tuples.
        """
        state = await self._published.ensure_state()
        return ObsidianGraphProjectionState(
            initialized=state.initialized,
            run_id=state.run_id,
            projection_version=state.projection_version,
            projection=ObsidianGraphProjection(
                nodes=state.projection.nodes,
                edges=state.projection.edges,
            ),
            issue_total=state.issue_total,
            issue_counts=state.issue_counts,
        )

    async def related_notes(
        self,
        note_id: str,
        limit: int,
    ) -> tuple[ObsidianGraphRelatedNote, ...]:
        """Rank relations from the projection captured before native work.

        Args:
            note_id: Stable identity whose neighbors are requested.
            limit: Maximum ranked neighbors to return.

        Returns:
            Ranked relations from the captured published state.
        """
        snapshot = await self._published.ensure_snapshot()
        ego_projection = snapshot.indexed.ego_subgraph(note_id)

        def read_related_notes() -> tuple[ObsidianGraphRelatedNote, ...]:
            """Read the captured ego subgraph through the Rust adapter.

            Returns:
                Ranked native relation results.
            """
            return related_notes(
                projection=ego_projection, note_id=note_id, limit=limit
            )

        # Published states are replaced as a whole; the captured projection stays stable.
        return await run_critical_sync(read_related_notes)

    async def context_evidence(
        self,
        note_ids: tuple[str, ...],
    ) -> tuple[ObsidianGraphContextEvidence, ...]:
        """Read evidence from the projection captured before native work.

        Args:
            note_ids: Recalled identities allowed in the evidence.

        Returns:
            Native evidence restricted to the requested identities.
        """
        snapshot = await self._published.ensure_snapshot()
        induced_projection = snapshot.indexed.induced_subgraph(note_ids)

        def read_context_evidence() -> tuple[ObsidianGraphContextEvidence, ...]:
            """Read captured evidence through the Rust adapter.

            Returns:
                Native evidence from the captured projection.
            """
            return context_evidence(projection=induced_projection, note_ids=note_ids)

        return await run_critical_sync(read_context_evidence)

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
        snapshot = await self._published.ensure_snapshot()
        return snapshot.indexed.neighborhood_subgraph(
            seed_note_ids,
            max_depth=max_depth,
            extra_note_ids=extra_note_ids,
        )

    async def issue_details(
        self,
    ) -> tuple[str | None, tuple[ObsidianGraphIssueDetail, ...]]:
        """Return the active projection run id and cached edge-level issue details.

        Returns:
            Pair of active projection run id and sorted cached issue details.
        """
        snapshot = await self._published.ensure_snapshot()
        return snapshot.state.run_id, snapshot.issue_details


class PostgreSqlObsidianGraphProjectionWriter(IObsidianGraphProjectionWriter):
    """Atomically publish complete graph projection rebuilds."""

    def __init__(self, published: _PublishedGraphProjectionState) -> None:
        """Bind publications to the paired reader's active-state owner.

        Args:
            published: Application-lifetime active-state owner.
        """
        self._published = published

    async def publish_rebuild(
        self,
        *,
        run_id: str,
        projection_version: int,
        projection: ObsidianGraphProjection,
        issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = (),
        issue_details: tuple[ObsidianGraphIssueDetail, ...] = (),
    ) -> None:
        """Atomically publish a sorted projection snapshot and cached diagnostics.

        Args:
            run_id: Nonblank application-owned run identity.
            projection_version: Positive contract version to publish.
            projection: Complete healthy projection snapshot.
            issue_counts: Diagnostic counts for the published run.
            issue_details: Edge-level diagnostic details for the published run.
        """
        if not run_id.strip():
            raise ValueError("run_id must not be blank")
        if projection_version <= 0:
            raise ValueError("projection_version must be positive")
        counts = tuple(issue_counts)
        state = ObsidianGraphProjectionState(
            initialized=True,
            run_id=run_id,
            projection_version=projection_version,
            projection=ObsidianGraphProjection(
                nodes=tuple(sorted(projection.nodes, key=lambda item: item.note_id)),
                edges=tuple(sorted(projection.edges, key=lambda item: item.edge_id)),
            ),
            issue_total=sum(item.count for item in counts),
            issue_counts=counts,
        )
        self._published.publish(state, issue_details=issue_details)


def create_postgresql_obsidian_graph_projection_repositories(
    database: Database,
    compute_provider: IObsidianGraphProjectionComputeProvider,
    batch_size: int = 500,
) -> ObsidianGraphProjectionRepositories:
    """Compose paired capabilities over one published-state owner.

    Args:
        database: Application database supplying cold-load sessions.
        compute_provider: Rust-backed source projection compute.
        batch_size: Maximum source rows per projection batch.

    Returns:
        Reader and writer sharing the same active projection.
    """
    published = _PublishedGraphProjectionState(
        database=database,
        compute_provider=compute_provider,
        batch_size=batch_size,
    )
    return ObsidianGraphProjectionRepositories(
        reader=PostgreSqlObsidianGraphProjectionReader(published),
        writer=PostgreSqlObsidianGraphProjectionWriter(published),
    )


def _issue_counts(
    issues: tuple[ObsidianGraphProjectionIssue, ...],
) -> tuple[ObsidianGraphProjectionIssueCount, ...]:
    """Count source diagnostics in stable code order.

    Args:
        issues: Non-fatal source diagnostics.

    Returns:
        Counts ordered by diagnostic code.
    """
    counts = Counter(issue.code for issue in issues)
    return tuple(
        ObsidianGraphProjectionIssueCount(code=code, count=count)
        for code, count in sorted(counts.items(), key=lambda item: item[0].value)
    )


def _stamp_issue_details(
    issue_details: tuple[ObsidianGraphIssueDetail, ...],
    *,
    run_id: str | None,
) -> tuple[ObsidianGraphIssueDetail, ...]:
    """Normalize cached issue details to edge-id order and active run id.

    Args:
        issue_details: Source issue details to sort and stamp.
        run_id: Active projection run identifier.

    Returns:
        Sorted tuple of issue details carrying the active run identifier.
    """
    if not issue_details:
        return ()
    stamped = (
        item
        if item.projection_run_id == run_id
        else replace(item, projection_run_id=run_id)
        for item in issue_details
    )
    return tuple(sorted(stamped, key=lambda item: item.edge_id))
