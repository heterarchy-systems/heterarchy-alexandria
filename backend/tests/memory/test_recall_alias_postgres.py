"""Real PostgreSQL alias recall and malformed-frontmatter regressions."""

from __future__ import annotations

import json
import math
import os
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import anyio
from sqlalchemy import event, text
from tests.contract_builder import build
from tests.memory.context_services import create_context_services
from tests.memory.noop_collaborators import noop_session_rollback
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.memory.application.retrieval.recall.recall_service import RecallService
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    ContextVectorRecall,
    validated_scope_identity,
)
from app.memory.domain.contracts.recall_contracts import RecallRequest
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import ContextScope, RagStrategy
from app.memory.domain.event_enum.recall_enums import RecallOutcome, RecallScopeMode
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_query_store import (
    ObsidianContextQueryStore,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import ObsidianRuntime
from app.shared.infrastructure.database import Database
from app.shared.types.embedding_types import EMBEDDING_VECTOR_DIMENSIONS
from app.shared.types.extra_types import JSONValue


class _ExactEmpty:
    """Typed exact resolver fake for alias routing tests."""

    async def resolve(
        self,
        selector: object,
        known_at: datetime | None = None,
    ) -> tuple[ContextSearchMatch, ...]:
        del selector
        return ()


async def _save_note(
    service: ObsidianRuntime,
    *,
    note_id: str,
    project: str,
    aliases: JSONValue,
    relative_path: str,
) -> None:
    await save_note(
        service.notes,
        build(
            ObsidianSaveNote,
            title="Canonical Architecture Note",
            body="# Canonical Architecture Note\n\nBody has no alias text.",
            alexandria_type=AlexandriaNoteType.CONTEXT,
            note_id=note_id,
            project=project,
            relative_path=relative_path,
            frontmatter={"scope": "PROJECT", "aliases": aliases},
        ),
    )


def test_real_postgres_alias_recall_scope_and_malformed_alias_safety(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[
        RecallOutcome,
        str | None,
        tuple[str, ...],
        RecallOutcome,
        dict[str, dict[str, object]],
    ]:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        try:
            async with database.session() as session:
                obsidian_service = create_test_obsidian_runtime(
                    repository=create_obsidian_index_repositories(session=session),
                    vault_path=str(tmp_path / "vault"),
                )
                await _save_note(
                    obsidian_service,
                    note_id="alias-primary",
                    project="alias-primary",
                    aliases=["  Rare Alias  "],
                    relative_path="Alexandria/Contexts/Alias Primary.md",
                )
                await _save_note(
                    obsidian_service,
                    note_id="alias-private",
                    project="other-project",
                    aliases=["Rare Alias"],
                    relative_path="Alexandria/Contexts/Alias Private.md",
                )
                await _save_note(
                    obsidian_service,
                    note_id="alias-malformed",
                    project="alias-primary",
                    aliases={"unexpected": "object"},
                    relative_path="Alexandria/Contexts/Alias Malformed.md",
                )
                await session.commit()
                context_service = create_context_services(
                    session=session,
                    retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                )
                temporal_service = MemoryTemporalRecallService(
                    context_service=context_service.retrieval,
                )
                recall_service = RecallService(
                    context_service=context_service.retrieval,
                    temporal_recall_service=temporal_service,
                    exact_selector_resolver=_ExactEmpty(),
                    session_rollback=noop_session_rollback,
                )
                recalled = await recall_service.recall(
                    build(
                        RecallRequest,
                        query="rare alias",
                        project="alias-primary",
                        scope_mode=RecallScopeMode.STRICT,
                        include_scopes=(ContextScope.PROJECT,),
                    )
                )
                malformed = await recall_service.recall(
                    build(
                        RecallRequest,
                        query="malformed alias",
                        project="alias-primary",
                        scope_mode=RecallScopeMode.STRICT,
                        include_scopes=(ContextScope.PROJECT,),
                    )
                )

                async def measure_fts(query: str) -> dict[str, object]:
                    for _ in range(2):
                        await context_service.retrieval.search(
                            query=query,
                            strategy=RagStrategy.FTS_ONLY,
                            limit=3,
                            project="alias-primary",
                            include_scopes=[ContextScope.PROJECT],
                            kind=None,
                            workspace_id=None,
                            agent_id=None,
                            user_id=None,
                            session_id=None,
                            include_lifecycle_statuses=None,
                            prefer_memory_functions=None,
                            created_after=None,
                            created_before=None,
                        )
                    sql_statements = 0
                    elapsed_ms: list[float] = []

                    def count_sql(
                        _connection: object,
                        _cursor: object,
                        statement: str,
                        _parameters: object,
                        _context: object,
                        _executemany: bool,
                    ) -> None:
                        nonlocal sql_statements
                        if "obsidian_files" in statement.casefold():
                            sql_statements += 1

                    event.listen(
                        database.engine.sync_engine,
                        "before_cursor_execute",
                        count_sql,
                    )
                    try:
                        for _ in range(20):
                            started = perf_counter_ns()
                            await context_service.retrieval.search(
                                query=query,
                                strategy=RagStrategy.FTS_ONLY,
                                limit=3,
                                project="alias-primary",
                                include_scopes=[ContextScope.PROJECT],
                                kind=None,
                                workspace_id=None,
                                agent_id=None,
                                user_id=None,
                                session_id=None,
                                include_lifecycle_statuses=None,
                                prefer_memory_functions=None,
                                created_after=None,
                                created_before=None,
                            )
                            elapsed_ms.append((perf_counter_ns() - started) / 1_000_000)
                    finally:
                        event.remove(
                            database.engine.sync_engine,
                            "before_cursor_execute",
                            count_sql,
                        )
                    return {
                        "samples": 20,
                        "sql_statements": sql_statements,
                        "p50_ms": median(elapsed_ms),
                        "p95_ms": sorted(elapsed_ms)[18],
                    }

                metrics = {
                    "alias": await measure_fts("rare alias"),
                    "control": await measure_fts("unmatched alias token"),
                }
                return (
                    recalled.outcome,
                    recalled.matches[0].provenance.title_alias_contribution
                    if recalled.matches
                    else None,
                    tuple(item.match.context.id for item in recalled.matches),
                    malformed.outcome,
                    metrics,
                )
        finally:
            await database.shutdown()

    outcome, contribution, ids, malformed_outcome, metrics = anyio.run(scenario)
    assert outcome is RecallOutcome.MATCHED
    assert contribution == "ALIAS"
    assert ids == ("obsidian:alias-primary",)
    assert malformed_outcome in {
        RecallOutcome.SEARCH_EXHAUSTED,
        RecallOutcome.NO_CONFIDENT_MATCH,
        RecallOutcome.DEGRADED_SEARCH,
    }
    Path("/tmp/alexandria-alias-after-fixture.json").write_text(
        json.dumps(metrics, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def test_postgres_fts_preserves_candidate_chunks_ranks_and_filters() -> None:
    """Reuse note scores without losing chunk-only or note-wide matches."""

    async def scenario() -> None:
        database = Database(os.environ["DATABASE_URL"])
        now = datetime(2026, 10, 22, tzinfo=UTC)
        try:
            async with database.session() as session:
                for note_id in (
                    "lexical",
                    "title",
                    "alias",
                    "chunk",
                    "excluded",
                    "policy-excluded",
                    "untagged",
                    "wrong-kind",
                    "archived",
                    "not-indexed",
                    "miss",
                ):
                    boosted = note_id in {
                        "title",
                        "excluded",
                        "policy-excluded",
                        "untagged",
                        "wrong-kind",
                        "archived",
                        "not-indexed",
                    }
                    session.add(
                        ObsidianFileORM(
                            note_id=note_id,
                            relative_path=f"Alexandria/{note_id}.md",
                            alexandria_type="skill"
                            if note_id == "wrong-kind"
                            else "context",
                            title="Evidence Intelligence" if boosted else "General",
                            status="archived" if note_id == "archived" else "current",
                            tags=["other"] if note_id == "untagged" else ["evidence"],
                            project="other" if note_id == "excluded" else "project-a",
                            content_hash="a" * 64,
                            frontmatter_json={"aliases": [" EVIDENCE   intelligence "]}
                            if note_id in {"alias", "policy-excluded"}
                            else {},
                            body="Evidence Intelligence source."
                            if note_id == "lexical"
                            else "Unrelated durable content.",
                            index_status="error"
                            if note_id == "not-indexed"
                            else "indexed",
                            size_bytes=100,
                            modified_at=now,
                            indexed_at=now,
                        )
                    )
                    await session.flush()
                    for index in range(2):
                        session.add(
                            ObsidianChunkORM(
                                id=f"{note_id}-{index}",
                                note_id=note_id,
                                chunk_index=index,
                                heading_path=None,
                                text="Evidence Intelligence"
                                if index == 0
                                and note_id in {"lexical", "chunk", "policy-excluded"}
                                else "Unrelated chunk.",
                                token_count=2,
                                content_hash="b" * 64,
                                created_at=now,
                            )
                        )
                await session.commit()
                for filtered in (False, True):
                    query = build_obsidian_fts_query(
                        "Evidence Intelligence",
                        limit=100,
                        project="project-a" if filtered else None,
                        alexandria_type=AlexandriaNoteType.CONTEXT
                        if filtered
                        else None,
                        tags=("evidence",) if filtered else None,
                        included_statuses=["current"] if filtered else None,
                        excluded_alexandria_types=None,
                        excluded_path_prefixes=None,
                        extra_file_predicate=(
                            ObsidianFileORM.note_id != "policy-excluded"
                            if filtered
                            else None
                        ),
                        original_query_text=None,
                    )
                    assert query is not None
                    actual = (
                        await session.execute(query.statement, dict(query.parameters))
                    ).all()
                    # Independent direct scoring reference over this fixture's known candidates.
                    expected = (
                        await session.execute(
                            text("""
                        SELECT c.id,
                            ts_rank_cd(to_tsvector('simple', coalesce(c.heading_path, '') || ' ' || c.text),
                                to_tsquery('simple', 'Evidence:* & Intelligence:*'))
                            + ts_rank_cd(to_tsvector('simple', f.title || ' ' || f.body || ' ' ||
                                coalesce(f.project, '') || ' ' || f.relative_path),
                                to_tsquery('simple', 'Evidence:* & Intelligence:*')) * 0.5::double precision
                            + CASE WHEN lower(trim(f.title)) = 'evidence intelligence'
                                THEN 1.0::double precision ELSE 0.0 END
                            + CASE WHEN f.note_id IN ('alias', 'policy-excluded')
                                THEN 1.0::double precision ELSE 0.0 END AS rank
                        FROM obsidian_chunks c JOIN obsidian_files f ON f.note_id = c.note_id
                        WHERE f.index_status = 'indexed' AND f.note_id <> 'miss'
                            AND (f.note_id <> 'chunk' OR c.chunk_index = 0)
                            AND (NOT :filtered OR (f.project = 'project-a' AND
                                f.alexandria_type = 'context' AND f.status = 'current'
                                AND f.note_id <> 'policy-excluded'
                                AND f.tags::jsonb @> '["evidence"]'::jsonb))
                    """),
                            {"filtered": filtered},
                        )
                    ).all()
                    assert {row.id: row.rank for row in actual} == dict(expected)
                    assert len(actual) == (7 if filtered else 17)
                    assert [row.rank for row in actual] == sorted(
                        (row.rank for row in actual), reverse=True
                    )
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_postgres_filtered_hnsw_vector_recall_avoids_topk_starvation() -> None:
    """Filtered HNSW vector recall returns selective project matches via iterative scan."""

    def unit_vector(angle: float, *, target_axis: int) -> tuple[float, ...]:
        values = [0.0] * EMBEDDING_VECTOR_DIMENSIONS
        values[0] = math.cos(angle)
        values[target_axis] = math.sin(angle)
        return tuple(values)

    async def scenario() -> tuple[
        tuple[str, str, str],
        list[str],
        list[str],
        list[float],
        list[float],
        str,
        int,
    ]:
        database = Database(os.environ["DATABASE_URL"])
        now = datetime(2026, 12, 7, tzinfo=UTC)
        model_name = "hnsw-iterative-scan-test"
        fingerprint_key = "hnsw-iterative-scan-fp"
        query_vector = unit_vector(0.0, target_axis=1)
        try:
            async with database.session() as write_session:
                # 260 noise chunks in project-a sit closer to query_vector than
                # any project-b chunk, exceeding hnsw.ef_search=200 globally.
                chunks_to_add: list[ObsidianChunkORM] = []
                for idx in range(260):
                    note_id = f"noise-a-{idx:03d}"
                    write_session.add(
                        ObsidianFileORM(
                            note_id=note_id,
                            relative_path=f"Alexandria/Noise/{note_id}.md",
                            alexandria_type="context",
                            title=f"Noise A {idx}",
                            status="current",
                            tags=["noise"],
                            project="project-a",
                            content_hash=f"{idx:064x}",
                            frontmatter_json={"scope": "PROJECT"},
                            body=f"Noise note {idx} in project-a.",
                            index_status="indexed",
                            size_bytes=64,
                            modified_at=now,
                            indexed_at=now,
                        )
                    )
                    chunks_to_add.append(
                        ObsidianChunkORM(
                            id=f"chunk-{note_id}",
                            note_id=note_id,
                            chunk_index=0,
                            heading_path="# Noise",
                            text=f"Noise chunk {idx} in project-a.",
                            token_count=5,
                            content_hash=f"{idx + 1000:064x}",
                            embedding=unit_vector(
                                0.01 + 0.0005 * idx,
                                target_axis=1,
                            ),
                            embedding_fingerprint_key=fingerprint_key,
                            embedding_indexed_at=now,
                            created_at=now,
                        )
                    )
                for idx in range(6):
                    note_id = f"target-b-{idx}"
                    write_session.add(
                        ObsidianFileORM(
                            note_id=note_id,
                            relative_path=f"Alexandria/Target/{note_id}.md",
                            alexandria_type="context",
                            title=f"Target B {idx}",
                            status="current",
                            tags=["target"],
                            project="project-b",
                            content_hash=f"{idx + 2000:064x}",
                            frontmatter_json={"scope": "PROJECT"},
                            body=f"Selective target note {idx} in project-b.",
                            index_status="indexed",
                            size_bytes=64,
                            modified_at=now,
                            indexed_at=now,
                        )
                    )
                    chunks_to_add.append(
                        ObsidianChunkORM(
                            id=f"chunk-{note_id}",
                            note_id=note_id,
                            chunk_index=0,
                            heading_path="# Target",
                            text=f"Selective target chunk {idx} in project-b.",
                            token_count=6,
                            content_hash=f"{idx + 3000:064x}",
                            embedding=unit_vector(
                                0.35 + 0.015 * idx,
                                target_axis=2,
                            ),
                            embedding_fingerprint_key=fingerprint_key,
                            embedding_indexed_at=now,
                            created_at=now,
                        )
                    )
                await write_session.flush()
                write_session.add_all(chunks_to_add)
                await write_session.commit()
                await write_session.execute(text("ANALYZE obsidian_files"))
                await write_session.execute(text("ANALYZE obsidian_chunks"))
                await write_session.commit()

            recall_project_a = ContextVectorRecall(
                query_embedding=query_vector,
                model_name=model_name,
                dimensions=EMBEDDING_VECTOR_DIMENSIONS,
                fingerprint_key=fingerprint_key,
                recall_filter=ContextRecallFilter(
                    limit=6,
                    kind=None,
                    scope_identity=validated_scope_identity(
                        (ContextScope.PROJECT,),
                        "project-a",
                        None,
                        None,
                        None,
                        None,
                    ),
                    lifecycle_statuses=None,
                    created_after=None,
                    created_before=None,
                ),
            )
            recall_project_b = ContextVectorRecall(
                query_embedding=query_vector,
                model_name=model_name,
                dimensions=EMBEDDING_VECTOR_DIMENSIONS,
                fingerprint_key=fingerprint_key,
                recall_filter=ContextRecallFilter(
                    limit=6,
                    kind=None,
                    scope_identity=validated_scope_identity(
                        (ContextScope.PROJECT,),
                        "project-b",
                        None,
                        None,
                        None,
                        None,
                    ),
                    lifecycle_statuses=None,
                    created_after=None,
                    created_before=None,
                ),
            )
            recall_project_b_top3 = ContextVectorRecall(
                query_embedding=query_vector,
                model_name=model_name,
                dimensions=EMBEDDING_VECTOR_DIMENSIONS,
                fingerprint_key=fingerprint_key,
                recall_filter=ContextRecallFilter(
                    limit=3,
                    kind=None,
                    scope_identity=validated_scope_identity(
                        (ContextScope.PROJECT,),
                        "project-b",
                        None,
                        None,
                        None,
                        None,
                    ),
                    lifecycle_statuses=None,
                    created_after=None,
                    created_before=None,
                ),
            )

            captured_vector_query: list[tuple[str, tuple[object, ...]]] = []

            def capture_vector_sql(
                _connection: object,
                _cursor: object,
                statement: str,
                parameters: object,
                _context: object,
                _executemany: bool,
            ) -> None:
                if "<=>" in statement and isinstance(parameters, tuple):
                    captured_vector_query.append((statement, parameters))

            async with database.session() as query_session:
                iterative_scan = str(
                    await query_session.scalar(text("SHOW hnsw.iterative_scan"))
                )
                ef_search = str(await query_session.scalar(text("SHOW hnsw.ef_search")))
                max_scan_tuples = str(
                    await query_session.scalar(text("SHOW hnsw.max_scan_tuples"))
                )
                hnsw_settings = (iterative_scan, ef_search, max_scan_tuples)

                # Force HNSW index scan (no seqscan/bitmap/sort fallback) so the
                # small test corpus exercises ix_obsidian_chunks_embedding_hnsw
                # just like the production corpus does.
                await query_session.execute(text("SET LOCAL enable_seqscan = off"))
                await query_session.execute(text("SET LOCAL enable_bitmapscan = off"))
                await query_session.execute(text("SET LOCAL enable_sort = off"))
                store = ObsidianContextQueryStore(session=query_session)
                noise_matches = await store.search_vector(recall_project_a)

                event.listen(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    capture_vector_sql,
                )
                try:
                    target_matches = await store.search_vector(recall_project_b)
                    top3_target_matches = await store.search_vector(
                        recall_project_b_top3
                    )
                finally:
                    event.remove(
                        database.engine.sync_engine,
                        "before_cursor_execute",
                        capture_vector_sql,
                    )

                assert captured_vector_query, "Expected pgvector <=> query execution"
                vector_sql, vector_params = captured_vector_query[0]
                raw_conn = await (await query_session.connection()).get_raw_connection()
                explain_rows = await raw_conn.driver_connection.fetch(
                    f"EXPLAIN {vector_sql}",
                    *vector_params,
                )
                plan_text = "\n".join(str(row[0]) for row in explain_rows)
                await query_session.rollback()

            # Negative control: disabling iterative_scan starves filtered HNSW Top-K.
            async with database.session() as control_session:
                await control_session.execute(text("SET LOCAL enable_seqscan = off"))
                await control_session.execute(text("SET LOCAL enable_bitmapscan = off"))
                await control_session.execute(text("SET LOCAL enable_sort = off"))
                await control_session.execute(
                    text("SET LOCAL hnsw.iterative_scan = 'off'")
                )
                starved_matches = await ObsidianContextQueryStore(
                    session=control_session
                ).search_vector(recall_project_b)
                await control_session.rollback()

            return (
                hnsw_settings,
                [match.context.id for match in target_matches],
                [match.context.id for match in top3_target_matches],
                [float(match.vector_score or 0.0) for match in target_matches],
                [float(match.vector_score or 0.0) for match in noise_matches],
                plan_text,
                len(starved_matches),
            )
        finally:
            await database.shutdown()

    (
        hnsw_settings,
        target_ids,
        top3_target_ids,
        target_scores,
        noise_scores,
        plan_text,
        starved_count,
    ) = anyio.run(scenario)

    assert hnsw_settings == ("relaxed_order", "200", "60000")
    assert "ix_obsidian_chunks_embedding_hnsw" in plan_text, plan_text
    assert target_ids == [f"obsidian:target-b-{idx}" for idx in range(6)]
    assert top3_target_ids == [f"obsidian:target-b-{idx}" for idx in range(3)]
    assert target_scores == sorted(target_scores, reverse=True)
    assert min(noise_scores) > max(target_scores)
    assert starved_count < 6
