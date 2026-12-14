"""Explicit rebuild/status operations for the PostgreSQL graph projection."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal
from uuid import uuid4

from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjectionIssue,
    ObsidianGraphProjectionIssueCount,
    ObsidianGraphProjectionSourceSnapshot,
)
from app.obsidian.domain.event_enum.obsidian_graph_enums import (
    GraphProjectionOperationFailureCode,
    GraphProjectionRebuildStatus,
    GraphProjectionStatus,
    ObsidianGraphProjectionIssueCode,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
    IObsidianGraphProjectionWriter,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)

PROJECTION_VERSION = 1


class ObsidianGraphProjectionSourceBuilderProtocol(ABC):
    """Projection source builder behavior consumed by rebuild operations."""

    @abstractmethod
    async def build(self) -> ObsidianGraphProjectionSourceSnapshot:
        """Return one read-only source snapshot for projection rebuild.

        Returns:
            Typed projection source snapshot.
        """


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianGraphProjectionOperationError:
    """One non-secret graph projection operation diagnostic."""

    code: GraphProjectionOperationFailureCode | ObsidianGraphProjectionIssueCode
    relative_path: str | None = None
    note_id: str | None = None
    edge_id: str | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianGraphProjectionRebuildReport:
    """Stable result contract for one explicit projection rebuild request."""

    status: GraphProjectionRebuildStatus
    graph_read_model: Literal["postgresql"]
    run_id: str
    scanned: int
    indexed: int
    updated: int
    skipped: int
    duration_seconds: float
    issue_total: int = 0
    issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = field(
        default_factory=tuple
    )
    issues: tuple[ObsidianGraphProjectionOperationError, ...] = field(
        default_factory=tuple
    )
    issues_truncated: bool = False
    errors: tuple[ObsidianGraphProjectionOperationError, ...] = field(
        default_factory=tuple
    )

    def __post_init__(self) -> None:
        """Normalize rebuild diagnostics to immutable tuples."""
        object.__setattr__(self, "errors", tuple(self.errors))
        object.__setattr__(self, "issues", tuple(self.issues))
        object.__setattr__(self, "issue_counts", tuple(self.issue_counts))


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianGraphProjectionStatusReport:
    """Stable status contract for the PostgreSQL graph projection."""

    status: GraphProjectionStatus
    graph_read_model: Literal["postgresql"]
    enabled: bool
    node_count: int
    edge_count: int
    run_id: str | None = None
    projection_version: int | None = None
    last_run_issue_total: int = 0
    last_run_issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = field(
        default_factory=tuple
    )
    errors: tuple[ObsidianGraphProjectionOperationError, ...] = field(
        default_factory=tuple
    )

    def __post_init__(self) -> None:
        """Normalize status diagnostics to immutable tuples."""
        object.__setattr__(self, "errors", tuple(self.errors))
        object.__setattr__(
            self, "last_run_issue_counts", tuple(self.last_run_issue_counts)
        )


class ObsidianGraphProjectionRebuildService:
    """Coordinate read-only source building with the PostgreSQL projection adapter."""

    def __init__(
        self,
        source_builder: ObsidianGraphProjectionSourceBuilderProtocol,
        reader: IObsidianGraphProjectionReader,
        writer: IObsidianGraphProjectionWriter,
        run_id_factory: Callable[[], str] | None = None,
        monotonic_seconds: Callable[[], float] | None = None,
        index_maintenance_coordinator: IndexMaintenanceCoordinator | None = None,
    ) -> None:
        """Create the graph projection operation service.

        Args:
            source_builder: Read-only builder over the current relational index/cache.
            reader: Published projection read capability.
            writer: Projection staging and publication capability.
            run_id_factory: Optional deterministic run id source for tests.
            monotonic_seconds: Optional monotonic clock for duration measurement.
        """
        self._source_builder = source_builder
        self._reader = reader
        self._writer = writer
        self._run_id_factory = run_id_factory or (lambda: str(uuid4()))
        self._monotonic_seconds = monotonic_seconds or monotonic
        self._index_maintenance_coordinator = (
            index_maintenance_coordinator or IndexMaintenanceCoordinator()
        )

    async def rebuild(
        self,
        include_issue_details: bool = False,
        issue_limit: int = 100,
        *,
        trigger: str | None = None,
    ) -> ObsidianGraphProjectionRebuildReport:
        """Run one explicit PostgreSQL graph projection rebuild.

        Args:
            include_issue_details: Include a bounded sample of non-fatal issues.
            issue_limit: Maximum issue details to return when sampling is enabled.
            trigger: Optional caller trigger label for maintenance diagnostics.

        Returns:
            Typed rebuild report with deterministic counts and diagnostics.
        """
        if issue_limit < 1:
            raise ValueError("issue_limit must be greater than zero")
        operation_name = (
            "graph_projection_rebuild"
            if not trigger
            else f"graph_projection_rebuild:{trigger}"
        )
        async with self._index_maintenance_coordinator.operation(operation_name):
            return await self._rebuild_enabled(
                include_issue_details=include_issue_details,
                issue_limit=issue_limit,
            )

    async def _rebuild_enabled(
        self,
        include_issue_details: bool,
        issue_limit: int,
    ) -> ObsidianGraphProjectionRebuildReport:
        """Build and activate one graph run while holding maintenance ownership.

        Args:
            include_issue_details: Whether to include issue details.
        """
        run_id = self._run_id_factory()
        started_at = self._monotonic_seconds()
        try:
            source_snapshot = await self._source_builder.build()
        except Exception as exc:
            return ObsidianGraphProjectionRebuildReport(
                status=GraphProjectionRebuildStatus.FAILED,
                graph_read_model="postgresql",
                run_id=run_id,
                scanned=0,
                indexed=0,
                updated=0,
                skipped=0,
                errors=(
                    _operation_failure(
                        code=GraphProjectionOperationFailureCode.SOURCE_BUILD_FAILED,
                        exc=exc,
                    ),
                ),
                duration_seconds=_duration(
                    started_at=started_at, ended_at=self._monotonic_seconds()
                ),
            )
        scanned = source_snapshot.metrics.scanned
        indexed = source_snapshot.metrics.indexed
        skipped = source_snapshot.metrics.skipped
        issue_counts = _issue_counts(source_snapshot.issues)
        issue_total = len(source_snapshot.issues)
        issues = (
            tuple(
                _operation_issue(issue)
                for issue in source_snapshot.issues[:issue_limit]
            )
            if include_issue_details
            else ()
        )
        issues_truncated = len(issues) < issue_total
        try:
            await self._writer.publish_rebuild(
                run_id=run_id,
                projection_version=PROJECTION_VERSION,
                projection=source_snapshot.projection,
                issue_counts=issue_counts,
                issue_details=source_snapshot.issue_details,
            )
        except Exception as exc:
            return ObsidianGraphProjectionRebuildReport(
                status=GraphProjectionRebuildStatus.FAILED,
                graph_read_model="postgresql",
                run_id=run_id,
                scanned=scanned,
                indexed=indexed,
                updated=0,
                skipped=skipped,
                issue_total=issue_total,
                issue_counts=issue_counts,
                issues=issues,
                issues_truncated=issues_truncated,
                errors=(
                    _operation_failure(
                        code=GraphProjectionOperationFailureCode.ADAPTER_WRITE_FAILED,
                        exc=exc,
                    ),
                ),
                duration_seconds=_duration(
                    started_at=started_at, ended_at=self._monotonic_seconds()
                ),
            )

        return ObsidianGraphProjectionRebuildReport(
            status=GraphProjectionRebuildStatus.COMPLETED,
            graph_read_model="postgresql",
            run_id=run_id,
            scanned=scanned,
            indexed=indexed,
            updated=indexed,
            skipped=skipped,
            issue_total=issue_total,
            issue_counts=issue_counts,
            issues=issues,
            issues_truncated=issues_truncated,
            duration_seconds=_duration(
                started_at=started_at, ended_at=self._monotonic_seconds()
            ),
        )

    async def status(self) -> ObsidianGraphProjectionStatusReport:
        """Return status without rebuilding or reading canonical Markdown.

        Returns:
            Typed projection status report.
        """
        try:
            state = await self._reader.state()
        except Exception as exc:
            return ObsidianGraphProjectionStatusReport(
                status=GraphProjectionStatus.UNAVAILABLE,
                graph_read_model="postgresql",
                enabled=True,
                node_count=0,
                edge_count=0,
                run_id=None,
                projection_version=None,
                errors=(
                    _operation_failure(
                        code=GraphProjectionOperationFailureCode.ADAPTER_STATUS_FAILED,
                        exc=exc,
                    ),
                ),
            )
        if not state.initialized:
            return ObsidianGraphProjectionStatusReport(
                status=GraphProjectionStatus.UNINITIALIZED,
                graph_read_model="postgresql",
                enabled=True,
                node_count=0,
                edge_count=0,
                run_id=None,
                projection_version=None,
                errors=(),
            )
        return ObsidianGraphProjectionStatusReport(
            status=GraphProjectionStatus.READY,
            graph_read_model="postgresql",
            enabled=True,
            node_count=len(state.projection.nodes),
            edge_count=len(state.projection.edges),
            run_id=state.run_id,
            projection_version=state.projection_version,
            last_run_issue_total=state.issue_total,
            last_run_issue_counts=state.issue_counts,
            errors=(),
        )


def _duration(started_at: float, ended_at: float) -> float:
    """Compute bounded non-negative monotonic duration rounded to microseconds.

    Args:
        started_at: Monotonic start timestamp in seconds.
        ended_at: Monotonic end timestamp in seconds.

    Returns:
        Rounded non-negative duration in seconds.
    """
    return round(max(0.0, ended_at - started_at), 6)


def _operation_failure(
    code: GraphProjectionOperationFailureCode,
    exc: Exception,
) -> ObsidianGraphProjectionOperationError:
    """Execute operation failure.

    Args:
        exc: Exception raised by the underlying operation.
    """
    return ObsidianGraphProjectionOperationError(
        code=code,
        detail=f"{type(exc).__name__} while updating PostgreSQL graph projection",
    )


def _operation_issue(
    issue: ObsidianGraphProjectionIssue,
) -> ObsidianGraphProjectionOperationError:
    """Map one non-fatal projection source issue to an operation diagnostic.

    Args:
        issue: Non-fatal projection source issue.

    Returns:
        Operation diagnostic carrying source issue coordinates.
    """
    return ObsidianGraphProjectionOperationError(
        code=issue.code,
        relative_path=issue.relative_path,
        note_id=issue.note_id,
        edge_id=issue.edge_id,
        detail=issue.detail,
    )


def _issue_counts(
    issues: tuple[ObsidianGraphProjectionIssue, ...],
) -> tuple[ObsidianGraphProjectionIssueCount, ...]:
    """Aggregate deterministic issue counts sorted by issue code.

    Args:
        issues: Non-fatal issues emitted during projection compute.

    Returns:
        Sorted per-code issue count summary.
    """
    counts = Counter(issue.code for issue in issues)
    return tuple(
        ObsidianGraphProjectionIssueCount(code=code, count=counts[code])
        for code in sorted(counts, key=lambda item: item.value)
    )
