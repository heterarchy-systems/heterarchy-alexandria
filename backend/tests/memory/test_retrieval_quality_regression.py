"""Golden-query integration tests for personal long-term-memory retrieval."""

from __future__ import annotations

from pathlib import Path

import anyio
from tests.memory.context_services import create_context_services, temporary_database
from tests.memory.obsidian_context_seed import seed_obsidian_context
from tests.memory.retrieval_quality_metrics import (
    GoldenRetrievalResult,
    mean_reciprocal_rank,
    recall_at_k,
)

from app.memory.domain.event_enum.context_enums import ContextKind, RagStrategy
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)


def _temporary_database(_unused: Path | None = None):
    return temporary_database()


def test_personal_memory_golden_queries_recall_expected_contexts(
    tmp_path: Path,
) -> None:
    """Representative Korean/technical queries should retrieve canonical notes."""

    async def scenario() -> tuple[GoldenRetrievalResult, ...]:
        async with (
            _temporary_database(tmp_path / "retrieval-quality.db") as database,
            database.session() as session,
        ):
            service = create_context_services(
                session=session,
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
            )
            vault_path = tmp_path / "vault"
            search_quality = await seed_obsidian_context(
                session,
                vault_path,
                note_id="golden_search_quality",
                kind=ContextKind.DECISION,
                title="검색 품질 개선 결정",
                body=(
                    "# 검색 품질 개선 결정\n\n"
                    "Golden query와 rank fusion을 검색 평가 기준으로 사용한다.\n"
                    "검색 품질은 golden query, Recall@K, MRR로 회귀 평가한다."
                ),
            )
            mcp_host = await seed_obsidian_context(
                session,
                vault_path,
                note_id="golden_mcp_host",
                kind=ContextKind.BUG_ROOT_CAUSE,
                title="MCP 421 Invalid Host 복구",
                body=(
                    "# MCP 421 Invalid Host 복구\n\n"
                    "MCP 421 오류는 transport host 설정으로 복구한다.\n"
                    "SERVICE_MCP_TRANSPORT_HOST를 점검한다."
                ),
            )
            compact = await seed_obsidian_context(
                session,
                vault_path,
                note_id="golden_compact",
                kind=ContextKind.DECISION,
                title="Memory Compact CURRENT 생명주기",
                body=(
                    "# Memory Compact CURRENT 생명주기\n\n"
                    "Memory Compact CURRENT 노트의 최신성 정책.\n"
                    "CURRENT compact는 refresh와 review를 거쳐 유지한다."
                ),
            )
            await seed_obsidian_context(
                session,
                vault_path,
                note_id="golden_noise",
                kind=ContextKind.RESEARCH,
                title="일반 운영 기록",
                body=(
                    "# 일반 운영 기록\n\n"
                    "검색과 MCP와 Memory Compact를 언급하는 잡음 문서.\n"
                    "검색 MCP Memory Compact 점검."
                ),
            )

            cases = (
                ("검색 품질 개선을 위해서 뭐가 있을까요?", search_quality),
                ("MCP 421 Invalid Host", mcp_host),
                ("Memory Compact CURRENT 생명주기", compact),
            )
            results: list[GoldenRetrievalResult] = []
            for query, expected_id in cases:
                pack = await service.retrieval.search(
                    query=query,
                    strategy=RagStrategy.FTS_ONLY,
                    limit=3,
                    project=None,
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
                results.append(
                    GoldenRetrievalResult(
                        query=query,
                        expected_context_ids=(expected_id,),
                        retrieved_context_ids=tuple(
                            match.context.id for match in pack.matches
                        ),
                    )
                )
            return tuple(results)

    results = anyio.run(scenario)

    assert recall_at_k(results, 1) == 1.0
    assert mean_reciprocal_rank(results) == 1.0
