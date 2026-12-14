"""Graph projection contract and in-memory repository behavior tests."""

from __future__ import annotations

import anyio
from tests.obsidian.graph.fakes.fake_obsidian_graph_projection_repository import (
    FakeObsidianGraphProjectionRepository,
)

from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
    ObsidianGraphProjectionEdge,
    ObsidianGraphProjectionNode,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianRelationType,
)


def _node(
    note_id: str,
    *,
    relative_path: str | None = None,
    title: str | None = None,
) -> ObsidianGraphProjectionNode:
    return ObsidianGraphProjectionNode(
        note_id=note_id,
        relative_path=relative_path or f"Alexandria/Contexts/{note_id}.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title=title or note_id,
        status="active",
        project="heterarchy-alexandria",
    )


def _edge(
    edge_id: str,
    *,
    source_note_id: str,
    target_note_id: str,
) -> ObsidianGraphProjectionEdge:
    return ObsidianGraphProjectionEdge(
        edge_id=edge_id,
        source_note_id=source_note_id,
        source_path=f"Alexandria/Contexts/{source_note_id}.md",
        target_note_id=target_note_id,
        target_path=f"Alexandria/Contexts/{target_note_id}.md",
        relation=ObsidianRelationType.RELATED,
        confidence=1.0,
        source_kind=ObsidianEdgeSourceKind.FRONTMATTER,
    )


def _projection(
    *,
    nodes: tuple[ObsidianGraphProjectionNode, ...] = (),
    edges: tuple[ObsidianGraphProjectionEdge, ...] = (),
) -> ObsidianGraphProjection:
    return ObsidianGraphProjection(nodes=nodes, edges=edges)


async def _activate(
    repository: FakeObsidianGraphProjectionRepository,
    projection: ObsidianGraphProjection,
    *,
    run_id: str,
) -> None:
    await repository.publish_rebuild(
        run_id=run_id,
        projection_version=1,
        projection=projection,
    )


def test_in_memory_repository_returns_stable_ranked_one_hop_traversal() -> None:
    async def scenario() -> tuple[tuple[str, str, str], ...]:
        repository = FakeObsidianGraphProjectionRepository()
        await _activate(
            repository,
            _projection(
                nodes=(_node("note-a"), _node("note-b"), _node("note-c")),
                edges=(
                    _edge("edge-a-c", source_note_id="note-a", target_note_id="note-c"),
                    _edge("edge-b-a", source_note_id="note-b", target_note_id="note-a"),
                ),
            ),
            run_id="active-run",
        )
        related = await repository.related_notes(note_id="note-a", limit=10)
        return tuple(
            (item.note_id, item.direction.value, item.edge_id) for item in related
        )

    assert anyio.run(scenario) == (
        ("note-c", "outgoing", "edge-a-c"),
        ("note-b", "incoming", "edge-b-a"),
    )


def test_neighborhood_snapshot_bounds_undirected_hops_and_includes_extra_notes() -> (
    None
):
    """Bounded k-hop expansion should drop distant nodes while keeping extra notes."""

    async def scenario() -> ObsidianGraphProjection:
        repository = FakeObsidianGraphProjectionRepository()
        await _activate(
            repository,
            _projection(
                nodes=(
                    _node("n0"),
                    _node("n1"),
                    _node("n2"),
                    _node("n3"),
                    _node("primary-extra"),
                ),
                edges=(
                    _edge("e0-1", source_note_id="n0", target_note_id="n1"),
                    _edge("e2-1", source_note_id="n2", target_note_id="n1"),
                    _edge("e2-3", source_note_id="n2", target_note_id="n3"),
                ),
            ),
            run_id="run-neighborhood",
        )
        return await repository.neighborhood_snapshot(
            ("n0",),
            max_depth=2,
            extra_note_ids=("primary-extra",),
        )

    subgraph = anyio.run(scenario)

    assert tuple(node.note_id for node in subgraph.nodes) == (
        "n0",
        "n1",
        "n2",
        "primary-extra",
    )
    assert tuple(edge.edge_id for edge in subgraph.edges) == ("e0-1", "e2-1")


def test_publish_rebuild_stamps_and_sorts_cached_issue_details() -> None:
    """Published issue details should carry the active run id in edge-id order."""

    async def scenario() -> tuple[str | None, tuple[ObsidianGraphIssueDetail, ...]]:
        repository = FakeObsidianGraphProjectionRepository()
        await repository.publish_rebuild(
            run_id="run-issues",
            projection_version=1,
            projection=_projection(nodes=(_node("note-a"),)),
            issue_details=(
                ObsidianGraphIssueDetail(
                    issue_id="id-z",
                    code="missing_target_note",
                    edge_id="edge-z",
                    source_note_id="note-a",
                    source_path="Alexandria/Contexts/note-a.md",
                    source_title="note-a",
                    target_path="MissingZ.md",
                    relation="related",
                    detail="missing",
                    projection_run_id=None,
                ),
                ObsidianGraphIssueDetail(
                    issue_id="id-a",
                    code="missing_target_note",
                    edge_id="edge-a",
                    source_note_id="note-a",
                    source_path="Alexandria/Contexts/note-a.md",
                    source_title="note-a",
                    target_path="MissingA.md",
                    relation="related",
                    detail="missing",
                    projection_run_id=None,
                ),
            ),
        )
        return await repository.issue_details()

    run_id, details = anyio.run(scenario)

    assert run_id == "run-issues"
    assert tuple(item.edge_id for item in details) == ("edge-a", "edge-z")
    assert tuple(item.projection_run_id for item in details) == (
        "run-issues",
        "run-issues",
    )


def test_rebuild_replaces_stale_projection_state() -> None:
    """A full rebuild should remove nodes and edges absent from its payload."""

    async def scenario() -> tuple[ObsidianGraphProjection, ObsidianGraphProjection]:
        repository = FakeObsidianGraphProjectionRepository()
        await _activate(
            repository,
            _projection(
                nodes=(_node("stale-a"), _node("stale-b")),
                edges=(
                    _edge(
                        "stale-edge",
                        source_note_id="stale-a",
                        target_note_id="stale-b",
                    ),
                ),
            ),
            run_id="old-run",
        )
        current = _projection(
            nodes=(_node("current-a"), _node("current-b")),
            edges=(
                _edge(
                    "current-edge",
                    source_note_id="current-a",
                    target_note_id="current-b",
                ),
            ),
        )
        await _activate(repository, current, run_id="current-run")
        first = await repository.snapshot()
        await _activate(repository, current, run_id="current-run")
        return first, await repository.snapshot()

    first, second = anyio.run(scenario)

    assert first == second
    assert tuple(node.note_id for node in second.nodes) == ("current-a", "current-b")
    assert tuple(edge.edge_id for edge in second.edges) == ("current-edge",)


def test_snapshot_orders_projection_items_by_stable_identity() -> None:
    """Snapshots should be deterministic regardless of projection input order."""

    async def scenario() -> ObsidianGraphProjection:
        repository = FakeObsidianGraphProjectionRepository()
        await _activate(
            repository,
            _projection(
                nodes=(_node("note-b"), _node("note-a")),
                edges=(
                    _edge(
                        "edge-b",
                        source_note_id="note-b",
                        target_note_id="note-a",
                    ),
                    _edge(
                        "edge-a",
                        source_note_id="note-a",
                        target_note_id="note-b",
                    ),
                ),
            ),
            run_id="run-ordered",
        )
        return await repository.snapshot()

    snapshot = anyio.run(scenario)

    assert tuple(node.note_id for node in snapshot.nodes) == ("note-a", "note-b")
    assert tuple(edge.edge_id for edge in snapshot.edges) == ("edge-a", "edge-b")


def test_snapshot_is_isolated_from_later_repository_mutation() -> None:
    """A returned snapshot should remain stable after repository updates."""

    async def scenario() -> tuple[ObsidianGraphProjection, ObsidianGraphProjection]:
        repository = FakeObsidianGraphProjectionRepository()
        await _activate(
            repository, _projection(nodes=(_node("note-a"),)), run_id="run-a"
        )
        first = await repository.snapshot()
        await _activate(
            repository, _projection(nodes=(_node("note-b"),)), run_id="run-b"
        )
        return first, await repository.snapshot()

    first, second = anyio.run(scenario)

    assert tuple(node.note_id for node in first.nodes) == ("note-a",)
    assert tuple(node.note_id for node in second.nodes) == ("note-b",)
