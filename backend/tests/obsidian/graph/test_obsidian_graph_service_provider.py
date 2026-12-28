"""Provider-only Obsidian related-note service contracts."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import cast

import anyio
import pytest
from dependency_injector import providers
from sqlalchemy import event
from tests.config_test_data import application_container
from tests.in_process_index_lock import create_test_index_maintenance_coordinator

from app.obsidian.application.graph.obsidian_graph_service import ObsidianGraphService
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphRelatedNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianIndexStatus,
    ObsidianRelationType,
)
from app.obsidian.domain.event_enum.obsidian_graph_enums import ObsidianGraphDirection
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_compute_provider import (
    create_native_obsidian_graph_projection_compute_provider,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.obsidian.infrastructure.repositories.reading.obsidian_index_note_store import (
    ObsidianIndexNoteStore,
)
from app.shared.exceptions.obsidian_exceptions import ObsidianGraphUnavailableError
from app.shared.infrastructure.database import Database


class _GraphRelatedNotes:
    def __init__(self, results: tuple[ObsidianGraphRelatedNote, ...]) -> None:
        self._results = results

    async def related_notes(
        self,
        note_id: str,
        limit: int,
    ) -> tuple[ObsidianGraphRelatedNote, ...]:
        assert note_id == "source"
        assert limit == 4
        return self._results


def _row(note_id: str) -> ObsidianFileORM:
    now = datetime.now(UTC)
    return ObsidianFileORM(
        note_id=note_id,
        relative_path=f"Alexandria/{note_id}.md",
        alexandria_type=AlexandriaNoteType.CONTEXT.value,
        title=note_id,
        status="active",
        tags=[],
        project="heterarchy-alexandria",
        content_hash=note_id,
        frontmatter_json={},
        body=f"# {note_id}",
        index_status=ObsidianIndexStatus.INDEXED.value,
        size_bytes=10,
        modified_at=now,
        indexed_at=now,
    )


def test_related_hydration_batches_ids_and_preserves_graph_results() -> None:
    """Repeated and missing targets keep graph order in one metadata and one bulk read."""

    async def scenario() -> None:
        graph_repository = _GraphRelatedNotes(
            (
                ObsidianGraphRelatedNote(
                    note_id="target-b",
                    edge_id="edge-b-first",
                    relation=ObsidianRelationType.CITES,
                    source_kind=ObsidianEdgeSourceKind.FRONTMATTER,
                    direction=ObsidianGraphDirection.OUTGOING,
                    score=0.91,
                ),
                ObsidianGraphRelatedNote(
                    note_id="missing",
                    edge_id="edge-missing",
                    relation=ObsidianRelationType.SUPPORTS,
                    source_kind=ObsidianEdgeSourceKind.USER_APPROVED,
                    direction=ObsidianGraphDirection.INCOMING,
                    score=0.82,
                ),
                ObsidianGraphRelatedNote(
                    note_id="target-a",
                    edge_id="edge-a",
                    relation=ObsidianRelationType.DERIVED_FROM,
                    source_kind=ObsidianEdgeSourceKind.WIKILINK,
                    direction=ObsidianGraphDirection.INCOMING,
                    score=0.73,
                ),
                ObsidianGraphRelatedNote(
                    note_id="target-b",
                    edge_id="edge-b-second",
                    relation=ObsidianRelationType.SUPERSEDES,
                    source_kind=ObsidianEdgeSourceKind.INFERRED,
                    direction=ObsidianGraphDirection.OUTGOING,
                    score=0.64,
                ),
            )
        )
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session() as session:
                session.add_all([_row("source"), _row("target-a"), _row("target-b")])
                await session.commit()
                store = ObsidianIndexNoteStore(session)
                with pytest.raises(ObsidianGraphUnavailableError):
                    await ObsidianGraphService(store, None).related_notes("source")
                reads: list[str] = []

                @event.listens_for(database.engine.sync_engine, "before_cursor_execute")
                def capture(conn, cursor, sql, params, ctx, many):
                    if "obsidian_files" in sql:
                        reads.append(sql)

                service = ObsidianGraphService(
                    repository=store,
                    graph_reader=cast(IObsidianGraphProjectionReader, graph_repository),
                )
                related = await service.related_notes("source", limit=4)
                assert len(reads) == 2
                assert "obsidian_files.body" not in reads[0]
                assert [r.note.body for r in related] == [
                    "# target-b",
                    "# target-a",
                    "# target-b",
                ]
                assert [
                    (
                        r.note.note_id,
                        r.edge_id,
                        r.relation,
                        r.direction,
                        r.source_kind,
                        r.score,
                    )
                    for r in related
                ] == [
                    (
                        r.note_id,
                        r.edge_id,
                        r.relation,
                        r.direction.value,
                        r.source_kind,
                        r.score,
                    )
                    for r in graph_repository._results
                    if r.note_id != "missing"
                ]
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_root_container_projection_capabilities_share_rebuild_publication() -> None:
    """Root singleton projections expose one reader/writer runtime state."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        session = database.session()
        container = application_container()
        container.database.override(providers.Object(database))
        container.db_session.override(providers.Object(session))
        container.graph_projection_compute_provider.override(
            providers.Object(create_native_obsidian_graph_projection_compute_provider())
        )
        container.index_maintenance_coordinator.override(
            providers.Object(create_test_index_maintenance_coordinator())
        )
        try:
            repositories = container.graph_projection_repositories()
            reader = container.graph_projection_reader()
            writer = container.graph_projection_writer()
            assert reader is repositories.reader
            assert writer is repositories.writer
            assert reader is not writer

            report = (
                await container.obsidian.graph_projection_rebuild_service().rebuild()
            )
            state = await reader.state()
        finally:
            await session.close()
            await database.shutdown()

        assert report.status == "completed"
        assert state.initialized is True
        assert state.run_id == report.run_id
