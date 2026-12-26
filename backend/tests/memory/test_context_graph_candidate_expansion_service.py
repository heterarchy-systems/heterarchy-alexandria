"""Phase 9 bounded AUTO graph candidate expansion contracts."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import anyio
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.memory.application.contexts.graph.context_graph_candidate_expansion_service import (
    ContextGraphCandidateExpansionService,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    ScopeIdentity,
    validated_scope_identity,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextContentFormat,
    ContextGraphDirection,
    ContextImportance,
    ContextKind,
    ContextScope,
    ContextSourceType,
    ContextStorageStatus,
)
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_hydrator import (
    ContextGraphHydratedCandidate,
    IContextGraphCandidateHydrator,
)
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_graph_candidate_hydrator import (
    ObsidianGraphCandidateHydrator,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphCandidatePathHop,
    ObsidianGraphCandidateSelectionResult,
    ObsidianGraphProjection,
    ObsidianGraphProjectionNode,
    ObsidianGraphSelectedCandidate,
    ObsidianGraphTitleRelevance,
    ObsidianGraphTraversalRequest,
    ObsidianGraphTraversalResult,
    ObsidianGraphTraversalVisit,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.domain.event_enum.obsidian_graph_enums import (
    ObsidianGraphTraversalDirection,
)
from app.obsidian.domain.repositories.obsidian_graph_candidate_selection_compute_provider import (
    IObsidianGraphCandidateSelectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.shared.infrastructure.database import Database

NOW = datetime(2026, 8, 26, tzinfo=UTC)


def _projection() -> ObsidianGraphProjection:
    return ObsidianGraphProjection(
        nodes=(
            ObsidianGraphProjectionNode(
                note_id="graph-bridge",
                relative_path="Contexts/graph-bridge.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="Graph Bridge",
                status="active",
                project="heterarchy-alexandria",
            ),
            ObsidianGraphProjectionNode(
                note_id="graph-target",
                relative_path="Contexts/graph-target.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="graph-target",
                status="active",
                project="heterarchy-alexandria",
            ),
        ),
        edges=(),
    )


class _ProjectionSource:
    def __init__(self, projection: ObsidianGraphProjection) -> None:
        self.projection = projection
        self.calls = 0
        self.neighborhood_calls: list[tuple[tuple[str, ...], int, tuple[str, ...]]] = []

    async def snapshot(self) -> ObsidianGraphProjection:
        self.calls += 1
        return self.projection

    async def neighborhood_snapshot(
        self,
        seed_note_ids: tuple[str, ...],
        max_depth: int,
        extra_note_ids: tuple[str, ...] = (),
    ) -> ObsidianGraphProjection:
        self.calls += 1
        self.neighborhood_calls.append((seed_note_ids, max_depth, extra_note_ids))
        return self.projection


class _RecordingSelector(IObsidianGraphCandidateSelectionComputeProvider):
    def __init__(self) -> None:
        self.calls: list[
            tuple[
                tuple[ObsidianGraphTraversalRequest, ...],
                tuple[str, ...],
                str,
                int,
                int,
            ]
        ] = []

    def select_candidates(
        self,
        projection: ObsidianGraphProjection,
        requests: tuple[ObsidianGraphTraversalRequest, ...],
        primary_note_ids: tuple[str, ...],
        query: str,
        max_candidates: int,
        min_shared_trigrams: int,
    ) -> ObsidianGraphCandidateSelectionResult:
        del projection
        self.calls.append(
            (
                requests,
                primary_note_ids,
                query,
                max_candidates,
                min_shared_trigrams,
            )
        )
        return ObsidianGraphCandidateSelectionResult(
            traversals=(
                ObsidianGraphTraversalResult(
                    request_id=requests[0].request_id,
                    start_note_id="primary-a",
                    start_found=True,
                    visits=(
                        ObsidianGraphTraversalVisit(note_id="primary-a", depth=0),
                        ObsidianGraphTraversalVisit(note_id="graph-bridge", depth=1),
                        ObsidianGraphTraversalVisit(note_id="graph-target", depth=2),
                    ),
                    truncated=False,
                ),
                ObsidianGraphTraversalResult(
                    request_id=requests[1].request_id,
                    start_note_id="primary-b",
                    start_found=True,
                    visits=(ObsidianGraphTraversalVisit(note_id="primary-b", depth=0),),
                    truncated=False,
                ),
            ),
            candidates=(
                ObsidianGraphSelectedCandidate(
                    note_id="graph-target",
                    min_depth=2,
                    seed_support=1,
                    shared_title_trigrams=8,
                    title_trigram_union=10,
                    path_hops=(
                        ObsidianGraphCandidatePathHop(
                            edge_id="edge-a-bridge",
                            source_note_id="primary-a",
                            target_note_id="graph-bridge",
                            relation="wikilink",
                            direction=ObsidianGraphTraversalDirection.OUTGOING,
                            depth=1,
                        ),
                        ObsidianGraphCandidatePathHop(
                            edge_id="edge-bridge-target",
                            source_note_id="graph-bridge",
                            target_note_id="graph-target",
                            relation="wikilink",
                            direction=ObsidianGraphTraversalDirection.OUTGOING,
                            depth=2,
                        ),
                    ),
                ),
            ),
            primary_title_relevance=(
                ObsidianGraphTitleRelevance(
                    note_id="primary-a",
                    shared_title_trigrams=2,
                    title_trigram_union=10,
                ),
                ObsidianGraphTitleRelevance(
                    note_id="primary-b",
                    shared_title_trigrams=5,
                    title_trigram_union=10,
                ),
            ),
        )


class _RecordingHydrator(IContextGraphCandidateHydrator):
    def __init__(self, *, visible_ids: frozenset[str] | None = None) -> None:
        self.calls: list[tuple[tuple[str, ...], ContextRecallFilter]] = []
        self.visible_calls: list[tuple[tuple[str, ...], ContextRecallFilter]] = []
        self._visible_ids = (
            frozenset({"graph-bridge", "graph-target"})
            if visible_ids is None
            else visible_ids
        )

    async def hydrate(
        self,
        note_ids: tuple[str, ...],
        recall_filter: ContextRecallFilter,
    ) -> tuple[ContextGraphHydratedCandidate, ...]:
        self.calls.append((note_ids, recall_filter))
        return (
            ContextGraphHydratedCandidate(
                note_id="graph-target",
                context=_context("graph-target"),
                chunk=_chunk("graph-target"),
            ),
        )

    async def visible_note_ids(
        self,
        note_ids: Sequence[str],
        recall_filter: ContextRecallFilter,
    ) -> frozenset[str]:
        requested = tuple(note_ids)
        self.visible_calls.append((requested, recall_filter))
        return frozenset(nid for nid in requested if nid in self._visible_ids)


class _FailIfCalledSelector(_RecordingSelector):
    def select_candidates(
        self,
        projection: ObsidianGraphProjection,
        requests: tuple[ObsidianGraphTraversalRequest, ...],
        primary_note_ids: tuple[str, ...],
        query: str,
        max_candidates: int,
        min_shared_trigrams: int,
    ) -> ObsidianGraphCandidateSelectionResult:
        raise AssertionError("selector must not run for mixed-source primary recall")


def test_expansion_uses_measured_profile_and_reranks_bounded_union() -> None:
    projection_source = _ProjectionSource(_projection())
    selector = _RecordingSelector()
    hydrator = _RecordingHydrator()
    service = ContextGraphCandidateExpansionService(
        projection_reader=projection_source,
        selector=selector,
        hydrator=hydrator,
    )
    recall_filter = _recall_filter()

    result = anyio.run(
        service.expand,
        "이 기억은 무엇과 관련되어 있고 어떤 graph relation이 있나?",
        [_match("primary-a", 0.9), _match("primary-b", 0.8)],
        recall_filter,
        3,
        2,
    )

    assert projection_source.calls == 1
    assert len(selector.calls) == 1
    requests, primary_ids, query, max_candidates, min_shared = selector.calls[0]
    assert primary_ids == ("primary-a", "primary-b")
    assert query.startswith("이 기억은")
    assert max_candidates == 3
    assert min_shared == 3
    assert len(requests) == 2
    assert all(request.direction.value == "both" for request in requests)
    assert all(request.relations == ("wikilink",) for request in requests)
    assert all(request.max_depth == 2 for request in requests)
    assert all(request.max_results == 50 for request in requests)
    assert hydrator.calls[0][0] == ("graph-target",)
    assert [match.context.id for match in result.matches] == [
        "graph-target",
        "primary-b",
        "primary-a",
    ]
    assert [match.graph_score for match in result.matches] == [0.8, 0.5, 0.2]
    graph_match = result.matches[0]
    assert graph_match.fts_score is None
    assert graph_match.vector_score is None
    assert len(graph_match.graph_evidence) == 2
    assert [item.direction for item in graph_match.graph_evidence] == [
        ContextGraphDirection.OUTGOING,
        ContextGraphDirection.OUTGOING,
    ]
    assert [item.distance for item in graph_match.graph_evidence] == [1, 2]
    assert graph_match.graph_evidence[0].source_context_id == "primary-a"
    assert graph_match.graph_evidence[0].target_context_id == "obsidian:graph-bridge"
    assert graph_match.graph_evidence[0].target_title == "Graph Bridge"
    assert graph_match.graph_evidence[1].source_context_id == "obsidian:graph-bridge"
    assert graph_match.graph_evidence[1].target_context_id == "graph-target"
    assert all(
        item.evidence_ref.startswith("graph:path:primary-a:graph-target:")
        for item in graph_match.graph_evidence
    )
    assert result.discovered_candidate_count == 2
    assert result.selected_candidate_count == 1
    assert result.hydrated_candidate_count == 1
    assert result.filtered_candidate_count == 0
    assert result.appended_candidate_count == 1


def test_expansion_preserves_mixed_source_primary_without_native_or_hydration_calls() -> (
    None
):
    projection_source = _ProjectionSource(_projection())
    selector = _FailIfCalledSelector()
    hydrator = _RecordingHydrator()
    service = ContextGraphCandidateExpansionService(
        projection_reader=projection_source,
        selector=selector,
        hydrator=hydrator,
    )
    obsidian = _match("primary-a", 0.9)
    foreign = _match("foreign", 0.8, obsidian_note_id=None)

    result = anyio.run(
        service.expand,
        "graph relation",
        [obsidian, foreign],
        _recall_filter(),
        5,
        2,
    )

    assert [match.context.id for match in result.matches] == ["primary-a", "foreign"]
    assert result.selected_candidate_count == 0
    assert result.warnings == (
        "Graph multi-hop expansion skipped because primary recall contains non-Obsidian sources.",
    )
    assert projection_source.calls == 0
    assert hydrator.calls == []


def _recall_filter() -> ContextRecallFilter:
    return ContextRecallFilter(
        limit=5,
        kind=None,
        scope_identity=ScopeIdentity(
            include_scopes=(ContextScope.PROJECT, ContextScope.GLOBAL),
            project="heterarchy-alexandria",
            workspace_id=None,
            agent_id=None,
            user_id=None,
            session_id=None,
        ),
        lifecycle_statuses=None,
        created_after=None,
        created_before=None,
    )


def _context(
    note_id: str,
    obsidian_note_id: str | None = None,
    *,
    project: str = "heterarchy-alexandria",
) -> ContextRecord:
    metadata = ContextMetadataPayload(canonical_context_id=f"obsidian:{note_id}")
    if obsidian_note_id is not None or note_id != "foreign":
        metadata["obsidian_note_id"] = obsidian_note_id or note_id
    return ContextRecord(
        id=note_id,
        kind=ContextKind.HANDOFF,
        title=note_id.replace("-", " ").title(),
        summary="summary",
        content="content",
        content_format=ContextContentFormat.MARKDOWN,
        project=project,
        scope=ContextScope.PROJECT,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        visibility=ContextScope.PROJECT,
        source_agent="test",
        source_type=ContextSourceType.IMPORTED,
        importance=ContextImportance.HIGH,
        tags=(),
        status=ContextStorageStatus.SAVED,
        quality_score=100,
        warnings=(),
        restore_prompt=None,
        context_metadata=metadata,
        created_at=NOW,
        updated_at=NOW,
        last_accessed_at=None,
        expires_at=None,
        archived_at=None,
        access_count=0,
        is_archived=False,
        memory_function=None,
    )


def _chunk(note_id: str) -> ContextChunkRecord:
    return ContextChunkRecord(
        id=f"chunk-{note_id}",
        context_id=note_id,
        chunk_index=0,
        heading=None,
        content=f"{note_id} content",
        token_count=3,
        content_hash=f"hash-{note_id}",
        chunk_metadata=ContextMetadataPayload(),
        created_at=NOW,
    )


def _match(
    note_id: str,
    score: float,
    *,
    obsidian_note_id: str | None = "auto",
    project: str = "heterarchy-alexandria",
) -> ContextSearchMatch:
    resolved_note_id = note_id if obsidian_note_id == "auto" else obsidian_note_id
    return ContextSearchMatch(
        context=_context(note_id, resolved_note_id, project=project),
        chunk=_chunk(note_id),
        score=score,
        fts_score=score,
        vector_score=None,
        why_retrieved="Primary retrieval evidence.",
        graph_score=None,
    )


class _TwoHopSelector(IObsidianGraphCandidateSelectionComputeProvider):
    def __init__(self, *, bridge_id: str, target_id: str) -> None:
        self._bridge_id = bridge_id
        self._target_id = target_id

    def select_candidates(
        self,
        projection: ObsidianGraphProjection,
        requests: tuple[ObsidianGraphTraversalRequest, ...],
        primary_note_ids: tuple[str, ...],
        query: str,
        max_candidates: int,
        min_shared_trigrams: int,
    ) -> ObsidianGraphCandidateSelectionResult:
        del projection, primary_note_ids, query, max_candidates, min_shared_trigrams
        return ObsidianGraphCandidateSelectionResult(
            traversals=(
                ObsidianGraphTraversalResult(
                    request_id=requests[0].request_id,
                    start_note_id="primary-a",
                    start_found=True,
                    visits=(
                        ObsidianGraphTraversalVisit(note_id="primary-a", depth=0),
                        ObsidianGraphTraversalVisit(note_id=self._bridge_id, depth=1),
                        ObsidianGraphTraversalVisit(note_id=self._target_id, depth=2),
                    ),
                    truncated=False,
                ),
            ),
            candidates=(
                ObsidianGraphSelectedCandidate(
                    note_id=self._target_id,
                    min_depth=2,
                    seed_support=1,
                    shared_title_trigrams=8,
                    title_trigram_union=10,
                    path_hops=(
                        ObsidianGraphCandidatePathHop(
                            edge_id="edge-seed-bridge",
                            source_note_id="primary-a",
                            target_note_id=self._bridge_id,
                            relation="wikilink",
                            direction=ObsidianGraphTraversalDirection.OUTGOING,
                            depth=1,
                        ),
                        ObsidianGraphCandidatePathHop(
                            edge_id="edge-bridge-target",
                            source_note_id=self._bridge_id,
                            target_note_id=self._target_id,
                            relation="wikilink",
                            direction=ObsidianGraphTraversalDirection.OUTGOING,
                            depth=2,
                        ),
                    ),
                ),
            ),
            primary_title_relevance=(
                ObsidianGraphTitleRelevance(
                    note_id="primary-a",
                    shared_title_trigrams=2,
                    title_trigram_union=10,
                ),
            ),
        )


@asynccontextmanager
async def _database() -> AsyncIterator[Database]:
    database = Database(database_url=os.environ["DATABASE_URL"])
    try:
        yield database
    finally:
        await database.shutdown()


def _project_scope(project: str) -> ScopeIdentity:
    return validated_scope_identity(
        include_scopes=(ContextScope.PROJECT,),
        project=project,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
    )


def test_d4_auto_two_hop_hidden_bridge_drops_target_with_zero_leak() -> None:
    hidden_bridge_id = "secret-bridge"
    hidden_bridge_title = "Confidential Other Project Bridge"
    projection = ObsidianGraphProjection(
        nodes=(
            ObsidianGraphProjectionNode(
                note_id="primary-a",
                relative_path="Alexandria/Contexts/Primary A.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="Primary A",
                status="active",
                project="alpha",
            ),
            ObsidianGraphProjectionNode(
                note_id=hidden_bridge_id,
                relative_path="Alexandria/Contexts/Secret Bridge.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title=hidden_bridge_title,
                status="active",
                project="secret-other-project",
            ),
            ObsidianGraphProjectionNode(
                note_id="graph-target",
                relative_path="Alexandria/Contexts/Graph Target.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="Graph Target",
                status="active",
                project="alpha",
            ),
        ),
        edges=(),
    )
    hydrator = _RecordingHydrator(visible_ids=frozenset({"graph-target"}))
    service = ContextGraphCandidateExpansionService(
        projection_reader=cast(
            IObsidianGraphProjectionReader, _ProjectionSource(projection)
        ),
        selector=_TwoHopSelector(bridge_id=hidden_bridge_id, target_id="graph-target"),
        hydrator=hydrator,
    )
    recall_filter = ContextRecallFilter(
        limit=5,
        kind=None,
        scope_identity=_project_scope("alpha"),
        lifecycle_statuses=None,
        created_after=None,
        created_before=None,
    )
    seed_match = _match(
        "primary-a",
        0.9,
        obsidian_note_id="primary-a",
        project="alpha",
    )

    result = anyio.run(
        service.expand,
        "graph relation target",
        [seed_match],
        recall_filter,
        5,
        2,
    )
    pack_text = repr(result.matches)

    assert [match.context.id for match in result.matches] == ["primary-a"]
    assert result.selected_candidate_count == 1
    assert result.hydrated_candidate_count == 1
    assert result.filtered_candidate_count == 1
    assert result.appended_candidate_count == 0
    assert hydrator.visible_calls == [((hidden_bridge_id,), recall_filter)]
    for match in result.matches:
        assert hidden_bridge_id not in match.context.id
        assert hidden_bridge_title not in match.context.title
        assert hidden_bridge_id not in match.why_retrieved
        assert hidden_bridge_title not in match.why_retrieved
        for evidence in match.graph_evidence:
            evidence_blob = (
                f"{evidence.source_context_id} {evidence.target_context_id} "
                f"{evidence.target_title} {evidence.evidence_ref}"
            )
            assert hidden_bridge_id not in evidence_blob
            assert hidden_bridge_title not in evidence_blob
    assert hidden_bridge_id not in pack_text
    assert hidden_bridge_title not in pack_text


def test_d4_real_postgres_hydrator_blocks_cross_project_hidden_bridge(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[frozenset[str], list[str], int]:
        vault = tmp_path / "vault"
        async with _database() as database, database.session() as session:
            await seed_obsidian_context(
                session,
                vault,
                note_id="primary-a",
                title="Primary Alpha",
                body="# Primary Alpha\n\nAlpha seed.",
                project="alpha",
                scope=ContextScope.PROJECT,
            )
            await seed_obsidian_context(
                session,
                vault,
                note_id="hidden-bridge",
                title="Secret Beta Bridge",
                body="# Secret Beta Bridge\n\nRestricted beta bridge.",
                project="beta",
                scope=ContextScope.PROJECT,
            )
            await seed_obsidian_context(
                session,
                vault,
                note_id="visible-target",
                title="Visible Alpha Target",
                body="# Visible Alpha Target\n\nVisible in alpha.",
                extra_frontmatter={"date": "2026-12-12"},
                project="alpha",
                scope=ContextScope.PROJECT,
            )

            await seed_obsidian_context(
                session,
                vault,
                note_id="future-bridge",
                title="Unreleased decision",
                body="Not yet available.",
                project="alpha",
                extra_frontmatter={
                    "date": "2026-12-12",
                    "available_at": "2099-01-01T00:00:00Z",
                },
            )
            recall_filter = ContextRecallFilter(
                limit=5,
                kind=None,
                scope_identity=_project_scope("alpha"),
                lifecycle_statuses=None,
                created_after=None,
                created_before=None,
                report_period="2026-12-12",
            )
            hydrator = ObsidianGraphCandidateHydrator(session=session)
            visible_ids = await hydrator.visible_note_ids(
                ("hidden-bridge", "primary-a", "future-bridge", "visible-target"),
                recall_filter,
            )
            projection = ObsidianGraphProjection(
                nodes=(
                    ObsidianGraphProjectionNode(
                        note_id="primary-a",
                        relative_path="Alexandria/Contexts/Primary Alpha.md",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        title="Primary Alpha",
                        status="active",
                        project="alpha",
                    ),
                    ObsidianGraphProjectionNode(
                        note_id="hidden-bridge",
                        relative_path="Alexandria/Contexts/Secret Beta Bridge.md",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        title="Secret Beta Bridge",
                        status="active",
                        project="beta",
                    ),
                    ObsidianGraphProjectionNode(
                        note_id="visible-target",
                        relative_path="Alexandria/Contexts/Visible Alpha Target.md",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        title="Visible Alpha Target",
                        status="active",
                        project="alpha",
                    ),
                ),
                edges=(),
            )
            expansion_service = ContextGraphCandidateExpansionService(
                projection_reader=cast(
                    IObsidianGraphProjectionReader, _ProjectionSource(projection)
                ),
                selector=_TwoHopSelector(
                    bridge_id="hidden-bridge",
                    target_id="visible-target",
                ),
                hydrator=hydrator,
            )
            seed_match = _match(
                "obsidian:primary-a",
                0.9,
                obsidian_note_id="primary-a",
                project="alpha",
            )
            result = await expansion_service.expand(
                "visible alpha target",
                [seed_match],
                recall_filter,
                5,
                2,
            )
            return (
                visible_ids,
                [match.context.id for match in result.matches],
                result.filtered_candidate_count,
            )

    visible_ids, match_ids, filtered_count = anyio.run(scenario)
    assert visible_ids == frozenset({"visible-target"})
    assert match_ids == ["obsidian:primary-a"]
    assert filtered_count == 1
