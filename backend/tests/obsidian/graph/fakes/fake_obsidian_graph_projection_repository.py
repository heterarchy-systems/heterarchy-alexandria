"""Real graph projection reader and writer over one in-memory published state."""

from __future__ import annotations

from typing import cast

from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjectionState,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.infrastructure.graph.postgresql_obsidian_graph_projection_repository import (
    PostgreSqlObsidianGraphProjectionReader,
    PostgreSqlObsidianGraphProjectionWriter,
    _PublishedGraphProjectionState,
)
from app.shared.infrastructure.database import Database


class FakeObsidianGraphProjectionRepository(
    PostgreSqlObsidianGraphProjectionReader,
    PostgreSqlObsidianGraphProjectionWriter,
):
    """Start uninitialized instead of cold loading the projection from PostgreSQL."""

    def __init__(self) -> None:
        published = _PublishedGraphProjectionState(
            database=cast(Database, object()),
            compute_provider=cast(IObsidianGraphProjectionComputeProvider, object()),
        )
        published.publish(
            ObsidianGraphProjectionState(
                initialized=False, run_id=None, projection_version=None
            )
        )
        super().__init__(published)
