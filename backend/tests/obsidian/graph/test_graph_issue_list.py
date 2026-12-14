"""Real PostgreSQL tests for the graph issue list diagnostics service."""

from __future__ import annotations

import os
from pathlib import Path

import anyio
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.obsidian.graph.fakes.fake_obsidian_graph_projection_repository import (
    FakeObsidianGraphProjectionRepository,
)

from app.obsidian.application.graph.diagnostics.obsidian_graph_issue_list_service import (
    ObsidianGraphIssueListService,
)
from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionRebuildService,
)
from app.obsidian.application.graph.projection.obsidian_graph_projection_source_builder import (
    ObsidianGraphProjectionSourceBuilder,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
    ObsidianGraphIssueListQuery,
    ObsidianGraphIssueListValidationError,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    IObsidianGraphProjectionSourceRepository,
    ObsidianGraphProjectionSourceEdge,
    ObsidianGraphProjectionSourceNote,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_compute_provider import (
    create_native_obsidian_graph_projection_compute_provider,
)
from app.obsidian.infrastructure.graph.postgresql_obsidian_graph_projection_repository import (
    create_postgresql_obsidian_graph_projection_repositories,
)
from app.obsidian.infrastructure.graph.sqlalchemy_obsidian_graph_projection_source import (
    SqlAlchemyObsidianGraphProjectionSource,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import create_obsidian_runtime
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.infrastructure.database import Database


def _save(title: str, note_id: str, body: str) -> ObsidianSaveNote:
    """Build one context save payload.

    Args:
        title: Note title.
        note_id: Stable note id.
        body: Note body.

    Returns:
        Save payload for the canonical context note.
    """
    return ObsidianSaveNote(
        title=title,
        body=body,
        alexandria_type=AlexandriaNoteType.CONTEXT,
        note_id=note_id,
        relative_path=f"Alexandria/Contexts/{note_id}.md",
        frontmatter={"scope": "GLOBAL"},
    )


def _issue_services(
    database: Database,
    session: AsyncSession,
) -> tuple[ObsidianGraphIssueListService, ObsidianGraphProjectionRebuildService]:
    """Wire the issue list service with the real compute authority.

    Args:
        database: Shared database lifecycle owner for the projection repository.
        session: Active session.

    Returns:
        Issue list service and projection rebuild service.
    """
    compute = create_native_obsidian_graph_projection_compute_provider()
    source = SqlAlchemyObsidianGraphProjectionSource(session=session)
    repositories = create_postgresql_obsidian_graph_projection_repositories(
        database=database,
        compute_provider=compute,
    )
    rebuild = ObsidianGraphProjectionRebuildService(
        source_builder=ObsidianGraphProjectionSourceBuilder(
            source=source,
            compute_provider=compute,
        ),
        reader=repositories.reader,
        writer=repositories.writer,
        index_maintenance_coordinator=IndexMaintenanceCoordinator(),
    )
    service = ObsidianGraphIssueListService(
        source=source,
        compute_provider=compute,
        projection_status=rebuild.status,
        reader=repositories.reader,
    )
    return service, rebuild


def test_graph_issue_list_reports_exact_source_and_target(tmp_path: Path) -> None:
    """A broken wikilink must surface with exact source and target detail."""

    async def scenario() -> tuple[list[str], list[str], list[str], str]:
        database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
        await database.initialize()
        session = database.session()
        vault_path = tmp_path / "issue-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            repository = create_obsidian_index_repositories(session=session)
            obsidian = create_obsidian_runtime(
                repository=repository,
                vault_path=str(vault_path),
                alexandria_root="Alexandria",
            )
            await obsidian.notes.save_note(
                _save("Hub Note", "ctx_issue_hub", "Hub body with no links.")
            )
            await obsidian.notes.save_note(
                _save(
                    "Broken Source",
                    "ctx_issue_source",
                    "See [[ctx_issue_missing]] for details.",
                )
            )
            service, rebuild = _issue_services(database=database, session=session)
            rebuild_report = await rebuild.rebuild()
            assert rebuild_report.status == "completed"
            result = await service.list_issues(
                ObsidianGraphIssueListQuery(code="missing_target_note", limit=50)
            )
            codes = [issue.code for issue in result.issues]
            sources = [issue.source_note_id for issue in result.issues]
            targets = [issue.target_path for issue in result.issues]
            issue_ids = [issue.issue_id for issue in result.issues]
        finally:
            await session.close()
            await database.shutdown()
        return codes, sources, targets, issue_ids[0] if issue_ids else ""

    codes, sources, targets, first_issue_id = anyio.run(scenario)
    assert codes == ["missing_target_note"]
    assert sources == ["ctx_issue_source"]
    assert targets == ["Alexandria/ctx_issue_missing.md"]
    assert len(first_issue_id) == 64


def test_graph_issue_list_filters_and_paginates(tmp_path: Path) -> None:
    """Code filters and keyset cursor must bound the returned page."""

    async def scenario() -> tuple[int, str | None, str]:
        database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
        await database.initialize()
        session = database.session()
        vault_path = tmp_path / "filter-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            repository = create_obsidian_index_repositories(session=session)
            obsidian = create_obsidian_runtime(
                repository=repository,
                vault_path=str(vault_path),
                alexandria_root="Alexandria",
            )
            await obsidian.notes.save_note(
                _save("Filter Source", "ctx_filter_source", "See [[ctx_absent]].")
            )
            await obsidian.notes.save_note(
                _save("Quiet", "ctx_quiet", "No links here.")
            )
            service, rebuild = _issue_services(database=database, session=session)
            rebuild_report = await rebuild.rebuild()
            assert rebuild_report.status == "completed"
            filtered = await service.list_issues(
                ObsidianGraphIssueListQuery(code="ambiguous_target_note", limit=50)
            )
            page = await service.list_issues(
                ObsidianGraphIssueListQuery(code="missing_target_note", limit=50)
            )
            invalid = "not-raised"
            try:
                await service.list_issues(ObsidianGraphIssueListQuery(limit=0))
            except ObsidianGraphIssueListValidationError:
                invalid = "raised"
            return (
                len(filtered.issues),
                page.next_cursor,
                invalid,
            )
        finally:
            await session.close()
            await database.shutdown()

    filtered_count, next_cursor, invalid = anyio.run(scenario)
    assert filtered_count == 0
    assert next_cursor is None
    assert invalid == "raised"


def test_graph_issue_query_rejects_invalid_limit() -> None:
    """Out-of-bounds limits must be rejected before any compute."""
    with pytest.raises(ObsidianGraphIssueListValidationError):
        ObsidianGraphIssueListQuery(limit=0)
    with pytest.raises(ObsidianGraphIssueListValidationError):
        ObsidianGraphIssueListQuery(limit=201)


def test_graph_issue_list_uses_cached_reader_without_sql_or_compute() -> None:
    """When a projection reader is wired, listing serves cached details directly."""

    class _FailingSource(IObsidianGraphProjectionSourceRepository):
        async def list_projection_notes(
            self,
        ) -> tuple[ObsidianGraphProjectionSourceNote, ...]:
            raise AssertionError("cached issue listing must not query source notes")

        async def list_projection_edges(
            self,
        ) -> tuple[ObsidianGraphProjectionSourceEdge, ...]:
            raise AssertionError("cached issue listing must not query source edges")

    class _FailingCompute(IObsidianGraphProjectionComputeProvider):
        def compute(
            self,
            notes: tuple[ObsidianGraphProjectionSourceNote, ...],
            edges: tuple[ObsidianGraphProjectionSourceEdge, ...],
            batch_size: int,
        ):  # type: ignore[override]
            del notes, edges, batch_size
            raise AssertionError("cached issue listing must not recompute projection")

    async def scenario() -> tuple[list[str], str | None, str | None]:
        repository = FakeObsidianGraphProjectionRepository()
        await repository.publish_rebuild(
            run_id="cached-run",
            projection_version=1,
            projection=ObsidianGraphProjection(),
            issue_details=(
                ObsidianGraphIssueDetail(
                    issue_id="i-1",
                    code="missing_target_note",
                    edge_id="edge-1",
                    source_note_id="src",
                    source_path="Alexandria/Src.md",
                    source_title="Src",
                    target_path="Missing1.md",
                    relation="related",
                    detail="missing",
                    projection_run_id=None,
                ),
                ObsidianGraphIssueDetail(
                    issue_id="i-2",
                    code="missing_target_note",
                    edge_id="edge-2",
                    source_note_id="src",
                    source_path="Alexandria/Src.md",
                    source_title="Src",
                    target_path="Missing2.md",
                    relation="related",
                    detail="missing",
                    projection_run_id=None,
                ),
            ),
        )
        service = ObsidianGraphIssueListService(
            source=_FailingSource(),
            compute_provider=_FailingCompute(),
            projection_status=lambda: pytest.fail("projection_status should not run"),
            reader=repository,
        )
        first_page = await service.list_issues(ObsidianGraphIssueListQuery(limit=1))
        second_page = await service.list_issues(
            ObsidianGraphIssueListQuery(limit=1, cursor=first_page.next_cursor)
        )
        return (
            [first_page.issues[0].edge_id, second_page.issues[0].edge_id],
            first_page.next_cursor,
            second_page.run_id,
        )

    edge_ids, next_cursor, run_id = anyio.run(scenario)
    assert edge_ids == ["edge-1", "edge-2"]
    assert next_cursor == "edge-1"
    assert run_id == "cached-run"


def test_graph_issue_list_recomputes_from_lightweight_source_when_reader_unwired(
    tmp_path: Path,
) -> None:
    """When no projection reader is wired, listing recomputes from lightweight source rows."""

    async def scenario() -> tuple[list[str], str | None]:
        database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
        await database.initialize()
        session = database.session()
        vault_path = tmp_path / "fallback-issue-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            repository = create_obsidian_index_repositories(session=session)
            obsidian = create_obsidian_runtime(
                repository=repository,
                vault_path=str(vault_path),
                alexandria_root="Alexandria",
            )
            await obsidian.notes.save_note(
                _save(
                    "Fallback Source",
                    "ctx_fallback_source",
                    "See [[ctx_fallback_missing]] for details.",
                )
            )
            compute = create_native_obsidian_graph_projection_compute_provider()
            source = SqlAlchemyObsidianGraphProjectionSource(session=session)
            repositories = create_postgresql_obsidian_graph_projection_repositories(
                database=database,
                compute_provider=compute,
            )
            rebuild = ObsidianGraphProjectionRebuildService(
                source_builder=ObsidianGraphProjectionSourceBuilder(
                    source=source,
                    compute_provider=compute,
                ),
                reader=repositories.reader,
                writer=repositories.writer,
                index_maintenance_coordinator=IndexMaintenanceCoordinator(),
                run_id_factory=lambda: "fallback-run",
            )
            await rebuild.rebuild()
            unwired_service = ObsidianGraphIssueListService(
                source=source,
                compute_provider=compute,
                projection_status=rebuild.status,
                reader=None,
            )
            result = await unwired_service.list_issues(
                ObsidianGraphIssueListQuery(code="missing_target_note", limit=50)
            )
            return [item.source_note_id for item in result.issues], result.run_id
        finally:
            await session.close()
            await database.shutdown()

    sources, run_id = anyio.run(scenario)
    assert sources == ["ctx_fallback_source"]
    assert run_id == "fallback-run"
