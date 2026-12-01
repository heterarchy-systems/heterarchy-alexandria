"""Golden-query integration tests for personal long-term-memory retrieval."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from tests.memory.context_retrieval_kernel_test_provider import (
    TestContextRetrievalKernelProvider,
)
from tests.memory.context_services import create_context_services
from tests.memory.obsidian_context_seed import seed_obsidian_context
from tests.memory.retrieval_quality_metrics import (
    GoldenRetrievalResult,
    mean_reciprocal_rank,
    recall_at_k,
)

from app.memory.domain.event_enum.context_enums import ContextKind, RagStrategy
from app.shared.infrastructure.database import Database


@asynccontextmanager
async def _temporary_database(path: Path) -> AsyncIterator[Database]:
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        yield database
    finally:
        await database.shutdown()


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
                retrieval_kernel_provider=TestContextRetrievalKernelProvider(),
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
