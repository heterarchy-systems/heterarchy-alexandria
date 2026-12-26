"""AUTO graph expansion, current seed admission and failure isolation."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import anyio
from tests.memory.context_services import create_context_services, temporary_database
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.memory.domain.contracts.context_recall_contracts import ContextRecallFilter
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import RagStrategy
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    ContextGraphCandidateExpansionResult,
    IContextGraphCandidateExpansionProvider,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


class _RecordingExpansion(IContextGraphCandidateExpansionProvider):
    def __init__(self) -> None:
        self.fail = False
        self.calls: list[tuple[str, tuple[str, ...], int, int]] = []

    async def expand(
        self,
        query: str,
        matches: list[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
        limit: int,
        graph_depth: int,
    ) -> ContextGraphCandidateExpansionResult:
        del recall_filter
        self.calls.append(
            (query, tuple(match.context.id for match in matches), limit, graph_depth)
        )
        if self.fail:
            raise RuntimeError("graphdb://reader:super-secret@example.test")
        return ContextGraphCandidateExpansionResult(matches=tuple(matches[:limit]))


def test_auto_expands_only_current_seeds_and_survives_graph_outage(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        async with temporary_database() as db, db.session() as session:
            for note_id in ("current", "future"):
                await seed_obsidian_context(
                    session,
                    tmp_path,
                    note_id=note_id,
                    project="alpha",
                    title=note_id,
                    body=f"Linked decision evidence for {note_id}.",
                    extra_frontmatter=(
                        {"valid_from": "2099-01-01T00:00:00Z"}
                        if note_id == "future"
                        else None
                    ),
                )
            expansion = _RecordingExpansion()
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                graph_candidate_expansion_provider=expansion,
            ).retrieval
            search = partial(
                service.search,
                query="linked decision",
                project="alpha",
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
            plain = await search(strategy=RagStrategy.HYBRID)
            assert len(plain.matches) == 2 and not expansion.calls
            await search(strategy=RagStrategy.AUTO)
            assert expansion.calls == [("linked decision", ("obsidian:current",), 5, 2)]
            expansion.fail = True
            degraded = await search(strategy=RagStrategy.AUTO)
            assert [m.context.id for m in degraded.matches] == ["obsidian:current"]
            warning = " ".join(degraded.warnings)
            assert (
                "GRAPH_EXPANSION_UNAVAILABLE" in warning and "RuntimeError" in warning
            )
            assert "super-secret" not in warning and "graphdb://" not in warning

    anyio.run(scenario)
