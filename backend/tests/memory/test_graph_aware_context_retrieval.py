"""Graph-aware Context recall contracts over the optional projection read model."""

from __future__ import annotations

from dataclasses import replace

import anyio
import pytest
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider
from tests.memory.noop_collaborators import (
    NoopContextEmbeddingBatchTransaction,
    NoopGraphCandidateExpansionProvider,
    NoopGraphSignalProvider,
    NoopSiblingChunkReader,
    StubContextSearchSource,
    make_context_match,
    noop_session_rollback,
)
from tests.obsidian.graph.fakes.fake_obsidian_graph_projection_repository import (
    FakeObsidianGraphProjectionRepository,
)

from app.memory.application.contexts.embedding.context_embedding_health_service import (
    RecallHealthTtlCache,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextVectorRecall,
)
from app.memory.domain.entities.context_read_models import (
    ContextPack,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextGraphDirection,
    RagStrategy,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    ContextGraphEnrichmentResult,
    IContextGraphSignalProvider,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.memory.interface.schemas.context.context_mapping import match_payload
from app.obsidian.application.graph.projection.obsidian_graph_context_signal_service import (
    ObsidianGraphContextSignalService,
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


class _HybridSearchSource(StubContextSearchSource):
    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        return [_match("skill", score=0.95), _match("decision", score=0.7)]


class _UnavailableGraphSignals(IContextGraphSignalProvider):
    async def enrich(
        self, matches: list[ContextSearchMatch]
    ) -> ContextGraphEnrichmentResult:
        raise RuntimeError(
            "graph unavailable at graphdb://reader:super-secret@example.test"
        )


class _ChangedGraphScoreSignals(IContextGraphSignalProvider):
    async def enrich(
        self, matches: list[ContextSearchMatch]
    ) -> ContextGraphEnrichmentResult:
        return ContextGraphEnrichmentResult(
            matches=(replace(matches[0], fts_score=0.01), *matches[1:]),
        )


def test_hybrid_scores_and_order_survive_unavailable_graph_lane() -> None:
    baseline = anyio.run(
        _search,
        NoopGraphSignalProvider(),
    )
    degraded = anyio.run(
        _search,
        _UnavailableGraphSignals(),
    )

    assert [match.context.id for match in degraded.matches] == [
        match.context.id for match in baseline.matches
    ]
    assert [match.score for match in degraded.matches] == [
        match.score for match in baseline.matches
    ]
    assert baseline.warnings == ()
    assert all(not match.graph_evidence for match in baseline.matches)
    assert degraded.effective_strategy is RagStrategy.HYBRID
    assert degraded.warnings == (
        "Graph context lane unavailable "
        "[GRAPH_CONTEXT_UNAVAILABLE; RuntimeError]; "
        "primary Context recall preserved.",
    )
    assert "super-secret" not in " ".join(degraded.warnings)
    assert "graphdb://" not in " ".join(degraded.warnings)


def test_available_graph_lane_explains_lineage_and_curation_evidence() -> None:
    repository = FakeObsidianGraphProjectionRepository()
    anyio.run(_replace_projection, repository, _projection())
    provider = ObsidianGraphContextSignalService(reader=repository)
    baseline = anyio.run(_search, NoopGraphSignalProvider())

    pack = anyio.run(
        _search,
        provider,
    )

    decision = next(match for match in pack.matches if match.context.id == "decision")
    assert [evidence.signal for evidence in decision.graph_evidence] == ["lineage"]
    assert [match.context.id for match in pack.matches] == [
        match.context.id for match in baseline.matches
    ]
    assert [match.score for match in pack.matches] == [
        match.score for match in baseline.matches
    ]
    assert "graph lineage" in decision.why_retrieved
    evidence_refs = [evidence.evidence_ref for evidence in decision.graph_evidence]
    assert "graph://decision/derived_from/skill" in evidence_refs
    assert "graph://decision/supersedes/legacy" not in evidence_refs
    assert [item["signal"] for item in match_payload(decision)["graph_evidence"]] == [
        "lineage"
    ]


def test_graph_lane_cannot_change_component_scores_or_primary_strategy() -> None:
    baseline = anyio.run(
        _search,
        NoopGraphSignalProvider(),
    )
    pack = anyio.run(
        _search,
        _ChangedGraphScoreSignals(),
    )

    assert pack.strategy is RagStrategy.AUTO
    assert pack.effective_strategy is RagStrategy.HYBRID
    assert [match.context.id for match in pack.matches] == [
        match.context.id for match in baseline.matches
    ]
    assert [match.score for match in pack.matches] == [
        match.score for match in baseline.matches
    ]
    assert [match.fts_score for match in pack.matches] == [
        match.fts_score for match in baseline.matches
    ]
    assert pack.warnings == (
        "Graph context lane returned invalid ranking; "
        "primary Context recall preserved.",
    )


def test_graph_lane_does_not_disclose_outside_result_target_metadata() -> None:
    repository = FakeObsidianGraphProjectionRepository()
    projection = ObsidianGraphProjection(
        nodes=(
            _node("decision", AlexandriaNoteType.CONTEXT),
            ObsidianGraphProjectionNode(
                note_id="outside-scope",
                relative_path="Contexts/Private/outside-scope.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="PRIVATE CUSTOMER CREDENTIAL ROTATION",
                status="current",
                project="other-project",
            ),
        ),
        edges=(
            _edge(
                "decision",
                "outside-scope",
                ObsidianRelationType.SUPERSEDES,
            ),
        ),
    )
    anyio.run(_replace_projection, repository, projection)

    result = anyio.run(
        ObsidianGraphContextSignalService(reader=repository).enrich,
        [_match("decision", score=0.9)],
    )

    recalled = result.matches[0]
    assert recalled.graph_evidence == ()
    assert recalled.why_retrieved == "PostgreSQL retrieval evidence."
    assert "outside-scope" not in recalled.why_retrieved
    assert "PRIVATE CUSTOMER" not in recalled.why_retrieved


@pytest.mark.parametrize(
    ("relation", "signal"),
    [
        (ObsidianRelationType.DERIVED_FROM, "lineage"),
        (ObsidianRelationType.SUPERSEDES, "supersedes_candidate"),
        (ObsidianRelationType.BLOCKS, "impact_analysis"),
        (ObsidianRelationType.RESOLVES, "impact_analysis"),
    ],
)
def test_directional_curation_relations_preserve_both_endpoint_semantics(
    relation: ObsidianRelationType,
    signal: str,
) -> None:
    repository = FakeObsidianGraphProjectionRepository()
    anyio.run(
        _replace_projection,
        repository,
        ObsidianGraphProjection(
            nodes=(
                _node("source", AlexandriaNoteType.CONTEXT),
                _node("target", AlexandriaNoteType.CONTEXT),
            ),
            edges=(_edge("source", "target", relation),),
        ),
    )

    result = anyio.run(
        ObsidianGraphContextSignalService(reader=repository).enrich,
        [_match("source", score=0.9), _match("target", score=0.8)],
    )

    outgoing = result.matches[0].graph_evidence[0]
    incoming = result.matches[1].graph_evidence[0]
    assert outgoing.signal == signal
    assert incoming.signal == signal
    assert outgoing.direction is ContextGraphDirection.OUTGOING
    assert incoming.direction is ContextGraphDirection.INCOMING
    assert outgoing.source_context_id == incoming.source_context_id == "source"
    assert outgoing.target_context_id == incoming.target_context_id == "target"
    assert "direction=outgoing" in result.matches[0].why_retrieved
    assert "direction=incoming" in result.matches[1].why_retrieved


async def _search(graph_signals: IContextGraphSignalProvider) -> ContextPack:
    source = _HybridSearchSource(
        [_match("decision", score=0.9), _match("skill", score=0.8)]
    )
    kernel = create_native_context_retrieval_kernel_provider()
    service = ContextSearchService(
        search_sources=[source],
        embedding_service=ContextEmbeddingService(
            provider=FakeEmbeddingProvider(),
            vector_retrieval_enabled=True,
            search_sources=[source],
            retrieval_kernel_provider=kernel,
            batch_transaction=NoopContextEmbeddingBatchTransaction(),
            health_cache=RecallHealthTtlCache(),
        ),
        retrieval_kernel_provider=kernel,
        graph_signal_provider=graph_signals,
        graph_candidate_expansion_provider=NoopGraphCandidateExpansionProvider(),
        sibling_chunk_reader=NoopSiblingChunkReader(),
        session_rollback=noop_session_rollback,
    )
    return await service.search(
        "resume decision lineage",
        strategy=RagStrategy.AUTO,
        project="heterarchy-alexandria",
        limit=5,
        kind=None,
        include_scopes=None,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        include_lifecycle_statuses=None,
        prefer_memory_functions=None,
        created_after=None,
        created_before=None,
    )


async def _replace_projection(
    repository: FakeObsidianGraphProjectionRepository,
    projection: ObsidianGraphProjection,
) -> None:
    await repository.publish_rebuild(
        run_id="g005-test",
        projection_version=1,
        projection=projection,
    )


def _match(note_id: str, *, score: float) -> ContextSearchMatch:
    return replace(
        make_context_match(
            note_id, score=score, vector_score=score, project="heterarchy-alexandria"
        ),
        why_retrieved="PostgreSQL retrieval evidence.",
    )


def _projection() -> ObsidianGraphProjection:
    nodes = tuple(
        ObsidianGraphProjectionNode(
            note_id=note_id,
            relative_path=f"Contexts/{note_id}.md",
            alexandria_type=note_type,
            title=note_id.title(),
            status="current",
            project="heterarchy-alexandria",
        )
        for note_id, note_type in (
            ("decision", AlexandriaNoteType.CONTEXT),
            ("skill", AlexandriaNoteType.SKILL),
            ("legacy", AlexandriaNoteType.CONTEXT),
        )
    )
    edges = (
        _edge("decision", "skill", ObsidianRelationType.DERIVED_FROM),
        _edge("decision", "legacy", ObsidianRelationType.SUPERSEDES),
    )
    return ObsidianGraphProjection(nodes=nodes, edges=edges)


def _node(
    note_id: str,
    note_type: AlexandriaNoteType,
) -> ObsidianGraphProjectionNode:
    return ObsidianGraphProjectionNode(
        note_id=note_id,
        relative_path=f"Contexts/{note_id}.md",
        alexandria_type=note_type,
        title=note_id.title(),
        status="current",
        project="heterarchy-alexandria",
    )


def _edge(
    source: str,
    target: str,
    relation: ObsidianRelationType,
) -> ObsidianGraphProjectionEdge:
    return ObsidianGraphProjectionEdge(
        edge_id=f"{source}:{relation.value}:{target}",
        source_note_id=source,
        source_path=f"Contexts/{source}.md",
        target_note_id=target,
        target_path=f"Contexts/{target}.md",
        relation=relation,
        confidence=1.0,
        source_kind=ObsidianEdgeSourceKind.FRONTMATTER,
    )
