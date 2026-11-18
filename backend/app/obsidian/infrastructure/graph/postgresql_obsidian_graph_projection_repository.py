"""PostgreSQL-backed active Obsidian graph projection repository."""

from __future__ import annotations

import asyncio
from collections import Counter

from app.obsidian.application.graph.projection.obsidian_graph_projection_source_builder import (
    ObsidianGraphProjectionSourceBuilder,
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
        self._state: ObsidianGraphProjectionState | None = None
        self._cold_load_lock = asyncio.Lock()

    async def ensure_state(self) -> ObsidianGraphProjectionState:
        """Load once while preserving a concurrently published rebuild.

        Returns:
            The active state after the scoped PostgreSQL session closes.
        """
        state = self._state
        if state is not None:
            return state
        async with self._cold_load_lock:
            state = self._state
            if state is not None:
                return state
            session_factory = self._database.session_factory()
            async with session_factory() as session:
                builder = ObsidianGraphProjectionSourceBuilder(
                    source=SqlAlchemyObsidianGraphProjectionSource(session),
                    compute_provider=self._compute_provider,
                    batch_size=self._batch_size,
                )
                snapshot = await builder.build()
            state = ObsidianGraphProjectionState(
                initialized=True,
                run_id="postgresql-current",
                projection_version=_PROJECTION_VERSION,
                projection=snapshot.projection,
                issue_total=len(snapshot.issues),
                issue_counts=_issue_counts(snapshot.issues),
            )
            active_state = self._state
            if active_state is not None:
                return active_state
            self._state = state
            return state

    def publish(self, state: ObsidianGraphProjectionState) -> None:
        """Replace the active state without yielding to another coroutine.

        Args:
            state: Fully staged state ready for readers.
        """
        self._state = state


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
        state = await self._published.ensure_state()
        projection = state.projection

        def read_related_notes() -> tuple[ObsidianGraphRelatedNote, ...]:
            """Read the captured projection through the Rust adapter.

            Returns:
                Ranked native relation results.
            """
            return related_notes(projection=projection, note_id=note_id, limit=limit)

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
        state = await self._published.ensure_state()
        projection = state.projection

        def read_context_evidence() -> tuple[ObsidianGraphContextEvidence, ...]:
            """Read captured evidence through the Rust adapter.

            Returns:
                Native evidence from the captured projection.
            """
            return context_evidence(projection=projection, note_ids=note_ids)

        return await run_critical_sync(read_context_evidence)


class PostgreSqlObsidianGraphProjectionWriter(IObsidianGraphProjectionWriter):
    """Stage one rebuild and publish its complete projection."""

    def __init__(self, published: _PublishedGraphProjectionState) -> None:
        """Own the single staging run for the paired reader.

        Args:
            published: Application-lifetime active-state owner.
        """
        self._published = published
        self._staging_run_id: str | None = None
        self._staging_version: int | None = None
        self._staging_nodes: list[ObsidianGraphProjectionNode] = []
        self._staging_edges: list[ObsidianGraphProjectionEdge] = []

    async def start_rebuild(self, run_id: str, projection_version: int) -> None:
        """Replace staging with the requested run and version.

        Args:
            run_id: Nonblank application-owned run identity.
            projection_version: Positive contract version to stage.
        """
        if not run_id.strip():
            raise ValueError("run_id must not be blank")
        if projection_version <= 0:
            raise ValueError("projection_version must be positive")
        self._staging_run_id = run_id
        self._staging_version = projection_version
        self._staging_nodes = []
        self._staging_edges = []

    async def write_rebuild_batch(
        self,
        run_id: str,
        projection_version: int,
        batch: ObsidianGraphProjection,
    ) -> None:
        """Append a batch belonging to the active staging run.

        Args:
            run_id: Active staging identity.
            projection_version: Active staging contract version.
            batch: Bounded nodes and edges to append.
        """
        self._require_staging(run_id=run_id, projection_version=projection_version)
        self._staging_nodes.extend(batch.nodes)
        self._staging_edges.extend(batch.edges)

    async def complete_rebuild(
        self,
        run_id: str,
        projection_version: int,
        issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = (),
    ) -> None:
        """Publish sorted staging and clear it without yielding.

        Args:
            run_id: Active staging identity.
            projection_version: Active staging contract version.
            issue_counts: Diagnostic counts for the published run.
        """
        self._require_staging(run_id=run_id, projection_version=projection_version)
        counts = tuple(issue_counts)
        state = ObsidianGraphProjectionState(
            initialized=True,
            run_id=run_id,
            projection_version=projection_version,
            projection=ObsidianGraphProjection(
                nodes=tuple(sorted(self._staging_nodes, key=lambda item: item.note_id)),
                edges=tuple(sorted(self._staging_edges, key=lambda item: item.edge_id)),
            ),
            issue_total=sum(item.count for item in counts),
            issue_counts=counts,
        )
        self._published.publish(state)
        self._clear_staging()

    async def abort_rebuild(self, run_id: str) -> None:
        """Discard staging only when its run identity matches.

        Args:
            run_id: Staging identity to discard.
        """
        if self._staging_run_id == run_id:
            self._clear_staging()

    def _require_staging(self, run_id: str, projection_version: int) -> None:
        """Require both the active staging identity and version.

        Args:
            run_id: Expected staging identity.
            projection_version: Expected staging version.
        """
        if (
            self._staging_run_id != run_id
            or self._staging_version != projection_version
        ):
            raise RuntimeError("graph projection rebuild is not active for this run")

    def _clear_staging(self) -> None:
        """Release the staging identity, version, nodes and edges."""
        self._staging_run_id = None
        self._staging_version = None
        self._staging_nodes = []
        self._staging_edges = []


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
