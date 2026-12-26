"""Context RAG behavior tests for Obsidian-backed Alexandria notes."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import anyio
from sqlalchemy import delete, event, select
from tests.contract_builder import build
from tests.memory.context_embedding_test_providers import (
    KeywordEmbeddingProvider,
    MeanPoolingUpgradeEmbeddingProvider,
)
from tests.memory.context_services import create_context_services, temporary_database
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextRecallFilter,
    ContextVectorRecall,
    validated_scope_identity,
)
from app.memory.domain.entities.context_read_models import ContextPack
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextScope,
    RagHealthState,
    RagStrategy,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_search_source import (
    SqlAlchemyObsidianContextSearchSource,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models import (
    obsidian_index_models as _obsidian_index_models,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)

_OBSIDIAN_MODELS_LOADED = _obsidian_index_models

_FIXED_STRATEGIES = (
    RagStrategy.FTS_ONLY,
    RagStrategy.VECTOR_ONLY,
    RagStrategy.HYBRID,
)


class CapturingEmbeddingProvider(KeywordEmbeddingProvider):
    """Embedding provider that records canonical document input text."""

    def __init__(self) -> None:
        self.document_texts: list[str] = []

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.document_texts.extend(texts)
        return super().embed_documents(texts)


def _temporary_database(_unused: Path | None = None):
    return temporary_database()


async def _search(
    retrieval: ContextSearchService,
    *,
    query: str,
    strategy: RagStrategy,
    limit: int,
    project: str | None = None,
    include_scopes: list[ContextScope] | None = None,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    session_id: str | None = None,
) -> ContextPack:
    """Search with every filter this module does not exercise switched off."""
    return await retrieval.search(
        query=query,
        strategy=strategy,
        limit=limit,
        project=project,
        kind=None,
        include_scopes=include_scopes,
        workspace_id=workspace_id,
        agent_id=agent_id,
        user_id=None,
        session_id=session_id,
        include_lifecycle_statuses=None,
        prefer_memory_functions=None,
        created_after=None,
        created_before=None,
    )


def test_context_rag_search_includes_obsidian_vault_fts_source(
    tmp_path: Path,
) -> None:
    """Context RAG should retrieve indexed Obsidian notes without duplicating data."""

    async def scenario() -> tuple[str, list[str], str]:
        async with (
            _temporary_database(tmp_path / "obsidian-rag.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            saved = await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Command Usage Handoff",
                    body=(
                        "# Command Usage Handoff\n\n"
                        "agent-remote command usage is dogfood-ready."
                    ),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="command_usage_handoff",
                    tags=["commands", "usage"],
                    project="omx-agent-adapter",
                    source="codex",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
            )
            pack = await _search(
                service.retrieval,
                query="command usage",
                strategy=RagStrategy.FTS_ONLY,
                limit=5,
                project="omx-agent-adapter",
            )

        return (
            saved.note_id,
            [match.context.id for match in pack.matches],
            [match.context.title for match in pack.matches],
        )

    note_id, context_ids, titles = anyio.run(scenario)

    assert set(context_ids) == {f"obsidian:{note_id}"}
    assert "Command Usage Handoff" in titles


def test_obsidian_fts_exact_title_outranks_body_frequency(tmp_path: Path) -> None:
    """An exact note title should outrank a document that repeats query terms in body."""

    async def scenario() -> list[tuple[str, float | None]]:
        async with (
            _temporary_database(tmp_path / "obsidian-rag-title-rank.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Alexandria Memory Steward Contract",
                    body="# Contract\n\nCanonical lifecycle policy.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="memory_steward_contract",
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Memory Steward Daily Health",
                    body=(
                        "# Daily Health\n\n"
                        + "Alexandria Memory Steward Contract health evidence. " * 3
                    ),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="memory_steward_daily_health",
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
            )
            pack = await _search(
                service.retrieval,
                query="Alexandria Memory Steward Contract",
                strategy=RagStrategy.FTS_ONLY,
                limit=2,
                project="heterarchy-alexandria",
            )
            return [(match.context.title, match.fts_score) for match in pack.matches]

    ranked = anyio.run(scenario)

    assert ranked[0][0] == "Alexandria Memory Steward Contract", ranked
    assert any(title == "Memory Steward Daily Health" for title, _score in ranked)


def test_obsidian_fts_bulk_hydrates_ranked_candidates(tmp_path: Path) -> None:
    """FTS candidate hydration must use bounded queries instead of N+1 gets."""

    async def scenario() -> tuple[int, int, int]:
        async with _temporary_database(tmp_path / "obsidian-rag-bulk.db") as database:
            async with database.session() as write_session:
                obsidian_service = create_test_obsidian_runtime(
                    repository=create_obsidian_index_repositories(
                        session=write_session
                    ),
                    vault_path=str(tmp_path / "vault"),
                )
                for index in range(6):
                    await save_note(
                        obsidian_service.notes,
                        build(
                            ObsidianSaveNote,
                            title=f"Bulk Recall Note {index}",
                            body=(
                                f"# Bulk Recall Note {index}\n\n"
                                "bulk-hydration-regression-token"
                            ),
                            alexandria_type=AlexandriaNoteType.CONTEXT,
                            note_id=f"bulk_recall_note_{index}",
                            project="heterarchy-alexandria",
                            frontmatter={"scope": "PROJECT"},
                        ),
                    )
                await write_session.commit()

            recall = ContextFtsRecall(
                query="bulk-hydration-regression-token",
                recall_filter=ContextRecallFilter(
                    limit=5,
                    kind=None,
                    scope_identity=validated_scope_identity(
                        (ContextScope.PROJECT, ContextScope.GLOBAL),
                        "heterarchy-alexandria",
                        None,
                        None,
                        None,
                        None,
                    ),
                    lifecycle_statuses=None,
                    created_after=None,
                    created_before=None,
                ),
                original_query=None,
            )
            statement_count = 0

            def count_statement(*_args: object, **_kwargs: object) -> None:
                nonlocal statement_count
                statement_count += 1

            event.listen(
                database.engine.sync_engine,
                "before_cursor_execute",
                count_statement,
            )
            try:
                async with database.session() as search_session:
                    source = SqlAlchemyObsidianContextSearchSource(
                        session=search_session
                    )
                    matches = await source.search_fts(recall)
                    first_statement_count = statement_count
                    statement_count = 0
                    repeated_matches = await source.search_fts(recall)
            finally:
                event.remove(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    count_statement,
                )
            assert len(repeated_matches) == len(matches)
            return first_statement_count, statement_count, len(matches)

    first_statement_count, repeated_statement_count, match_count = anyio.run(scenario)

    assert first_statement_count <= 2
    assert repeated_statement_count <= 2
    assert match_count == 5


def test_obsidian_vector_bulk_hydrates_ranked_candidates(tmp_path: Path) -> None:
    """Vector candidate hydration must use one rank query and two bulk loads."""

    async def scenario() -> tuple[int, int]:
        async with _temporary_database(
            tmp_path / "obsidian-vector-bulk.db"
        ) as database:
            async with database.session() as write_session:
                obsidian_service = create_test_obsidian_runtime(
                    repository=create_obsidian_index_repositories(
                        session=write_session
                    ),
                    vault_path=str(tmp_path / "vault"),
                )
                provider = KeywordEmbeddingProvider()
                for index in range(6):
                    await save_note(
                        obsidian_service.notes,
                        build(
                            ObsidianSaveNote,
                            title=f"Vector Recall Note {index}",
                            body=(
                                f"# Vector Recall Note {index}\n\n"
                                "semantic-target vector-bulk-regression-token"
                            ),
                            alexandria_type=AlexandriaNoteType.CONTEXT,
                            note_id=f"vector_recall_note_{index}",
                            project="heterarchy-alexandria",
                            frontmatter={"scope": "PROJECT"},
                        ),
                    )
                service = create_context_services(
                    retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                    session=write_session,
                    embedding_provider=provider,
                    vector_retrieval_enabled=True,
                )
                await service.maintenance.reindex_embeddings(limit=50, force=True)
                await write_session.commit()

            recall = ContextVectorRecall(
                query_embedding=tuple(provider.embed_query("query-alias")),
                model_name=provider.model_name,
                dimensions=provider.dimensions,
                fingerprint_key=provider.fingerprint().key(),
                recall_filter=ContextRecallFilter(
                    limit=5,
                    kind=None,
                    scope_identity=validated_scope_identity(
                        (ContextScope.PROJECT, ContextScope.GLOBAL),
                        "heterarchy-alexandria",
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
            statement_count = 0

            def count_statement(*_args: object, **_kwargs: object) -> None:
                nonlocal statement_count
                statement_count += 1

            event.listen(
                database.engine.sync_engine,
                "before_cursor_execute",
                count_statement,
            )
            try:
                async with database.session() as search_session:
                    matches = await SqlAlchemyObsidianContextSearchSource(
                        session=search_session
                    ).search_vector(recall)
            finally:
                event.remove(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    count_statement,
                )
            return statement_count, len(matches)

    statement_count, match_count = anyio.run(scenario)

    assert statement_count <= 2
    assert match_count == 5


def test_obsidian_embedding_input_includes_title_heading_and_content(
    tmp_path: Path,
) -> None:
    """Canonical Obsidian vectors should use the versioned metadata input format."""

    async def scenario() -> tuple[int, list[str]]:
        async with (
            _temporary_database(tmp_path / "obsidian-embedding-input.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Metadata Embedding Note",
                    body=(
                        "# Metadata Embedding Note\n\n"
                        "Overview.\n\n"
                        "## Retrieval Evidence\n\n"
                        "semantic-target canonical content."
                    ),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="metadata_embedding_note",
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            provider = CapturingEmbeddingProvider()
            context_service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=provider,
                vector_retrieval_enabled=True,
            )
            rebuilt = await context_service.maintenance.reindex_embeddings(
                limit=20, force=True
            )
            return rebuilt.updated, provider.document_texts

    updated, document_texts = anyio.run(scenario)

    assert updated >= 1
    assert any(
        document_text.startswith(
            "Title: Metadata Embedding Note\nHeading: Retrieval Evidence\n\n"
        )
        and "semantic-target canonical content." in document_text
        for document_text in document_texts
    )


def test_context_rag_excludes_ops_and_noncurrent_notes_by_default(
    tmp_path: Path,
) -> None:
    """Default Obsidian RAG should avoid operational and non-current recall noise."""

    async def scenario() -> list[str]:
        async with (
            _temporary_database(tmp_path / "obsidian-rag-visibility.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Canonical Recall Policy",
                    body="# Canonical\n\nrecall-visibility-policy durable guidance.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="canonical_recall_policy",
                    project="heterarchy-alexandria",
                    status="active",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Operational Recall Noise",
                    body="# Operational\n\nrecall-visibility-policy operational transcript.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="operational_recall_noise",
                    relative_path="_Ops/Chats/operational_recall_noise.md",
                    project="heterarchy-alexandria",
                    status="active",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Superseded Recall Policy",
                    body="# Superseded\n\nrecall-visibility-policy outdated draft.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="superseded_recall_policy",
                    project="heterarchy-alexandria",
                    status="superseded",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Archived Recall Policy",
                    body="# Archived\n\nrecall-visibility-policy archived note.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="archived_recall_policy",
                    project="heterarchy-alexandria",
                    status="archived",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
            )
            pack = await _search(
                service.retrieval,
                query="recall-visibility-policy",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                project="heterarchy-alexandria",
            )
            return [match.context.id for match in pack.matches]

    context_ids = anyio.run(scenario)

    assert context_ids == ["obsidian:canonical_recall_policy"]


def test_obsidian_context_scope_identity_round_trip_filters_recall(
    tmp_path: Path,
) -> None:
    """Obsidian Context reindex should preserve scope identity for recall."""

    async def scenario() -> tuple[
        dict[str, str],
        dict[str, object],
        list[str],
        list[str],
        list[str],
        list[str],
    ]:
        async with (
            _temporary_database(tmp_path / "obsidian-scope-round-trip.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            fixtures = [
                build(
                    ObsidianSaveNote,
                    title="A Agent Memory",
                    body="# A Agent Memory\n\nscope-round-trip-token agent A.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_agent_a",
                    project="agent-platform",
                    frontmatter={
                        "scope": "AGENT",
                        "agent_id": "hermes-coding",
                        "workspace_id": "default",
                        "visibility": "PROJECT",
                        "provenance": {
                            "source_actor_id": "hermes-coding",
                            "source_actor_type": "AGENT",
                            "source_run_id": "run-001",
                            "external_run_id": "external-001",
                            "artifact_refs": ["artifact://test-results.json"],
                            "evidence_refs": ["context://decision-001"],
                            "confidence": "HIGH",
                        },
                    },
                ),
                build(
                    ObsidianSaveNote,
                    title="B Agent Memory",
                    body="# B Agent Memory\n\nscope-round-trip-token agent B.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_agent_b",
                    project="agent-platform",
                    frontmatter={
                        "scope": "AGENT",
                        "agent_id": "hermes-research",
                        "workspace_id": "default",
                    },
                ),
                build(
                    ObsidianSaveNote,
                    title="A Agent Other Workspace",
                    body=(
                        "# A Agent Other Workspace\n\n"
                        "scope-round-trip-token other workspace."
                    ),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_agent_a_other_workspace",
                    project="agent-platform",
                    frontmatter={
                        "scope": "AGENT",
                        "agent_id": "hermes-coding",
                        "workspace_id": "workspace-other",
                    },
                ),
                build(
                    ObsidianSaveNote,
                    title="A Session Memory",
                    body="# A Session Memory\n\nscope-round-trip-token session A.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_session_a",
                    project="agent-platform",
                    frontmatter={
                        "scope": "SESSION",
                        "session_id": "session-a",
                        "workspace_id": "default",
                    },
                ),
                build(
                    ObsidianSaveNote,
                    title="Shared Project Memory",
                    body="# Shared Project Memory\n\nscope-round-trip-token project.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_project_shared",
                    project="agent-platform",
                    frontmatter={
                        "scope": "PROJECT",
                        "workspace_id": "default",
                    },
                ),
            ]
            for fixture in fixtures:
                await save_note(obsidian_service.notes, fixture)

            markdown_path = (
                tmp_path
                / "vault"
                / "Alexandria"
                / "Contexts"
                / "Projects"
                / "A Agent Memory.md"
            )
            markdown = markdown_path.read_text(encoding="utf-8")

            await session.execute(delete(ObsidianChunkORM))
            await session.execute(delete(ObsidianFileORM))
            await session.commit()
            reindex = await obsidian_service.vault.reindex()

            indexed_rows = await session.scalars(
                select(ObsidianFileORM).order_by(ObsidianFileORM.note_id)
            )
            frontmatter_by_id = {
                row.note_id: row.frontmatter_json for row in indexed_rows.all()
            }
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            await service.maintenance.reindex_embeddings(limit=20, force=True)

            agent_pack = await _search(
                service.retrieval,
                query="scope-round-trip-token",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                project="agent-platform",
                agent_id="hermes-coding",
                workspace_id="default",
                include_scopes=[ContextScope.AGENT, ContextScope.PROJECT],
            )
            session_pack = await _search(
                service.retrieval,
                query="scope-round-trip-token",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                session_id="session-a",
                workspace_id="default",
                include_scopes=[ContextScope.SESSION],
            )
            vector_pack = await _search(
                service.retrieval,
                query="scope-round-trip-token",
                strategy=RagStrategy.VECTOR_ONLY,
                limit=10,
                project="agent-platform",
                agent_id="hermes-coding",
                workspace_id="default",
                include_scopes=[ContextScope.AGENT, ContextScope.PROJECT],
            )
            hybrid_pack = await _search(
                service.retrieval,
                query="scope-round-trip-token",
                strategy=RagStrategy.HYBRID,
                limit=10,
                project="agent-platform",
                agent_id="hermes-coding",
                workspace_id="default",
                include_scopes=[ContextScope.AGENT, ContextScope.PROJECT],
            )

        assert reindex.errors == ()
        assert "scope: AGENT" in markdown
        assert "agent_id: hermes-coding" in markdown
        assert frontmatter_by_id["ctx_agent_a"]["scope"] == "AGENT"
        assert frontmatter_by_id["ctx_agent_a"]["agent_id"] == "hermes-coding"
        assert frontmatter_by_id["ctx_agent_a"]["source_actor_id"] == "hermes-coding"
        assert frontmatter_by_id["ctx_agent_a"]["source_actor_type"] == "AGENT"
        assert frontmatter_by_id["ctx_agent_a"]["source_run_id"] == "run-001"
        assert frontmatter_by_id["ctx_agent_a"]["external_run_id"] == "external-001"
        assert frontmatter_by_id["ctx_agent_a"]["artifact_refs"] == [
            "artifact://test-results.json"
        ]
        assert frontmatter_by_id["ctx_agent_a"]["evidence_refs"] == [
            "context://decision-001"
        ]
        assert frontmatter_by_id["ctx_agent_a"]["confidence"] == "HIGH"
        assert frontmatter_by_id["ctx_agent_a"]["visibility"] == "PROJECT"
        assert len(str(frontmatter_by_id["ctx_agent_a"]["content_hash"])) == 64
        agent_match = next(
            match
            for match in agent_pack.matches
            if match.context.id == "obsidian:ctx_agent_a"
        )
        return (
            {
                key: str(frontmatter_by_id["ctx_agent_a"][key])
                for key in (
                    "scope",
                    "workspace_id",
                    "agent_id",
                    "project",
                    "visibility",
                )
            },
            dict(agent_match.context.context_metadata),
            [match.context.id for match in agent_pack.matches],
            [match.context.id for match in session_pack.matches],
            [match.context.id for match in vector_pack.matches],
            [match.context.id for match in hybrid_pack.matches],
        )

    identity, metadata, agent_ids, session_ids, vector_ids, hybrid_ids = anyio.run(
        scenario
    )

    assert identity == {
        "scope": "AGENT",
        "workspace_id": "default",
        "agent_id": "hermes-coding",
        "project": "agent-platform",
        "visibility": "PROJECT",
    }
    assert metadata["lifecycle_status"] == "active"
    assert len(str(metadata["content_hash"])) == 64
    assert metadata["provenance"] == {
        "source_actor_id": "hermes-coding",
        "source_actor_type": "AGENT",
        "source_run_id": "run-001",
        "external_run_id": "external-001",
        "artifact_refs": ["artifact://test-results.json"],
        "evidence_refs": ["context://decision-001"],
        "confidence": "HIGH",
    }
    assert set(agent_ids) == {"obsidian:ctx_agent_a", "obsidian:ctx_project_shared"}
    assert session_ids == ["obsidian:ctx_session_a"]
    assert set(vector_ids) == {"obsidian:ctx_agent_a", "obsidian:ctx_project_shared"}
    assert set(hybrid_ids) == {"obsidian:ctx_agent_a", "obsidian:ctx_project_shared"}


def test_obsidian_scope_filter_runs_before_candidate_limit(
    tmp_path: Path,
) -> None:
    """Cross-scope candidates must not crowd valid results out of top-N recall."""

    async def scenario() -> dict[RagStrategy, list[str]]:
        async with (
            _temporary_database(tmp_path / "obsidian-scope-candidates.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            for index in range(12):
                await save_note(
                    obsidian_service.notes,
                    build(
                        ObsidianSaveNote,
                        title=f"Distractor Agent {index}",
                        body="# Distractor\n\nscope-candidate-token exact match.",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        note_id=f"ctx_distractor_{index}",
                        project="agent-platform",
                        frontmatter={
                            "scope": "AGENT",
                            "agent_id": "hermes-research",
                        },
                    ),
                )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Target Agent",
                    body="# Target\n\nscope-candidate-token exact match.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_target_agent",
                    project="agent-platform",
                    frontmatter={
                        "scope": "AGENT",
                        "agent_id": "hermes-coding",
                    },
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            await service.maintenance.reindex_embeddings(limit=100, force=True)
            results: dict[RagStrategy, list[str]] = {}
            for strategy in _FIXED_STRATEGIES:
                pack = await _search(
                    service.retrieval,
                    query="scope-candidate-token",
                    strategy=strategy,
                    limit=1,
                    agent_id="hermes-coding",
                    include_scopes=[ContextScope.AGENT],
                )
                results[strategy] = [match.context.id for match in pack.matches]
        return results

    assert anyio.run(scenario) == {
        RagStrategy.FTS_ONLY: ["obsidian:ctx_target_agent"],
        RagStrategy.VECTOR_ONLY: ["obsidian:ctx_target_agent"],
        RagStrategy.HYBRID: ["obsidian:ctx_target_agent"],
    }


def test_obsidian_context_duplicate_and_supersede_lifecycle(
    tmp_path: Path,
) -> None:
    """Canonical Context saves should deduplicate and preserve supersede history."""

    async def scenario() -> tuple[str, str, str, str, list[str], list[str]]:
        async with (
            _temporary_database(tmp_path / "obsidian-context-lifecycle.db") as database,
            database.session() as session,
        ):
            service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            old = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Original Decision",
                    body="# Original\n\ndurable-supersede-token original content.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_original",
                    status="current",
                    project="agent-platform",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            duplicate = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Duplicate Decision",
                    body="# Original\n\ndurable-supersede-token original content.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_duplicate",
                    status="current",
                    project="agent-platform",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            replacement = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Replacement Decision",
                    body="# Replacement\n\ndurable-supersede-token replacement content.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_replacement",
                    status="current",
                    project="agent-platform",
                    frontmatter={
                        "scope": "PROJECT",
                        "supersedes_context_id": "ctx_original",
                    },
                ),
            )
            original_after = await service.notes.reader.read_note_by_path(
                old.relative_path
            )
            context_service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
            )
            recall = await _search(
                context_service.retrieval,
                query="durable-supersede-token",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                project="agent-platform",
                include_scopes=[ContextScope.PROJECT],
            )
            duplicate_path = (
                tmp_path
                / "vault"
                / "Alexandria"
                / "Contexts"
                / "Projects"
                / "Duplicate Decision.md"
            )
        return (
            old.note_id,
            duplicate.note_id,
            replacement.note_id,
            original_after.body,
            [match.context.id for match in recall.matches],
            [str(duplicate_path.exists()), original_after.status],
        )

    old_id, duplicate_id, replacement_id, old_body, recall_ids, lifecycle = anyio.run(
        scenario
    )

    assert duplicate_id == old_id
    assert replacement_id == "ctx_replacement"
    assert "original content" in old_body
    assert recall_ids == ["obsidian:ctx_replacement"]
    assert lifecycle == ["False", "superseded"]


def test_context_rag_returns_one_best_chunk_per_obsidian_note(
    tmp_path: Path,
) -> None:
    """Context packs should not spend the result budget on duplicate note chunks."""

    async def scenario() -> list[str]:
        async with (
            _temporary_database(tmp_path / "obsidian-rag-dedupe.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Multi Chunk Recall Playbook",
                    body=(
                        "# First\n\ncontext-dedupe-token first guidance.\n\n"
                        "# Second\n\ncontext-dedupe-token second guidance.\n\n"
                        "# Third\n\ncontext-dedupe-token third guidance."
                    ),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="multi_chunk_recall_playbook",
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Single Chunk Recall Playbook",
                    body="# Single\n\ncontext-dedupe-token separate guidance.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="single_chunk_recall_playbook",
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
            )
            pack = await _search(
                service.retrieval,
                query="context-dedupe-token",
                strategy=RagStrategy.FTS_ONLY,
                limit=10,
                project="heterarchy-alexandria",
            )
            return [match.context.id for match in pack.matches]

    context_ids = anyio.run(scenario)

    assert context_ids.count("obsidian:multi_chunk_recall_playbook") == 1
    assert context_ids.count("obsidian:single_chunk_recall_playbook") == 1
    assert len(context_ids) == 2


def test_context_embedding_reindex_backfills_obsidian_chunks_for_vector_search(
    tmp_path: Path,
) -> None:
    """Context embedding reindex should make Obsidian chunks vector-searchable."""

    async def scenario() -> tuple[int, int, list[str]]:
        async with (
            _temporary_database(tmp_path / "obsidian-vector-rag.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Semantic Target Note",
                    body="# Semantic Target\n\nsemantic-target belongs to the vault.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="semantic_target_note",
                    project="omx-agent-adapter",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Distractor Note",
                    body="# Distractor\n\ndistractor belongs elsewhere.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="distractor_note",
                    project="omx-agent-adapter",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )

            before = await _search(
                service.retrieval,
                query="query-alias",
                strategy=RagStrategy.VECTOR_ONLY,
                limit=1,
                project="omx-agent-adapter",
            )
            result = await service.maintenance.reindex_embeddings(limit=10)
            after = await _search(
                service.retrieval,
                query="query-alias",
                strategy=RagStrategy.VECTOR_ONLY,
                limit=1,
                project="omx-agent-adapter",
            )

        assert before.matches == ()
        return (
            result.scanned,
            result.updated,
            [match.context.id for match in after.matches],
        )

    scanned, updated, context_ids = anyio.run(scenario)

    assert scanned >= 2
    assert updated >= 2
    assert context_ids == ["obsidian:semantic_target_note"]


def test_context_rag_status_detects_obsidian_embedding_fingerprint_mismatch(
    tmp_path: Path,
) -> None:
    """Obsidian source vectors should be blocked until fingerprint reindex runs."""

    async def scenario() -> tuple[str, str, int, list[str], list[str | None]]:
        async with (
            _temporary_database(tmp_path / "obsidian-fingerprint-rag.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Semantic Target Note",
                    body="# Semantic Target\n\nsemantic-target belongs to the vault.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="semantic_target_note",
                    project="omx-agent-adapter",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            old_service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            await old_service.maintenance.reindex_embeddings(limit=10)

            upgraded_service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=MeanPoolingUpgradeEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            health = await upgraded_service.maintenance.rag_health_with_index_status()
            before = await _search(
                upgraded_service.retrieval,
                query="query-alias",
                strategy=RagStrategy.VECTOR_ONLY,
                limit=1,
                project="omx-agent-adapter",
            )
            rebuilt = await upgraded_service.maintenance.reindex_embeddings(limit=10)
            after = await _search(
                upgraded_service.retrieval,
                query="query-alias",
                strategy=RagStrategy.VECTOR_ONLY,
                limit=1,
                project="omx-agent-adapter",
            )
            chunks = (await session.scalars(select(ObsidianChunkORM))).all()
            pooling_modes: list[str | None] = []
            for chunk in chunks:
                if chunk.embedding_fingerprint_key is None:
                    pooling_modes.append(None)
                else:
                    payload = json.loads(chunk.embedding_fingerprint_key)
                    pooling_modes.append(payload.get("pooling_mode"))

        return (
            health.embedding.value,
            before.effective_strategy.value,
            rebuilt.updated,
            [match.context.id for match in after.matches],
            pooling_modes,
        )

    health_status, before_strategy, updated, context_ids, pooling_modes = anyio.run(
        scenario
    )

    assert health_status == RagHealthState.REINDEX_REQUIRED.value
    assert before_strategy == RagStrategy.FTS_ONLY.value
    assert updated >= 1
    assert context_ids == ["obsidian:semantic_target_note"]
    assert "mean-v2" in pooling_modes


def test_pending_unembedded_note_keeps_hybrid_and_vector_recall_active(
    tmp_path: Path,
) -> None:
    """Saving a new unembedded note alongside embedded notes must keep HYBRID/VECTOR_ONLY active."""

    async def scenario() -> None:
        async with (
            _temporary_database(
                tmp_path / "obsidian-pending-hybrid-rag.db"
            ) as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Semantic Target Note",
                    body="# Semantic Target\n\nsemantic-target belongs to the vault.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="semantic_target_note",
                    project="omx-agent-adapter",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=KeywordEmbeddingProvider(),
                vector_retrieval_enabled=True,
            )
            reindexed = await service.maintenance.reindex_embeddings(limit=10)
            assert reindexed.updated >= 1

            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Newly Written Pending Note",
                    body="# Pending\n\nNewly saved note awaiting background embedding.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="newly_written_pending_note",
                    project="omx-agent-adapter",
                    frontmatter={"scope": "PROJECT"},
                ),
            )

            health = await service.maintenance.rag_health_with_index_status()
            assert health.embedding is RagHealthState.HEALTHY
            assert health.default_strategy is RagStrategy.HYBRID
            assert health.warnings == ()
            assert len(health.source_statuses) == 1
            source_status = health.source_statuses[0]
            assert source_status.status is RagHealthState.HEALTHY
            assert source_status.current_rows >= 1
            assert source_status.missing_rows >= 1
            assert source_status.stale_rows == source_status.missing_rows

            hybrid_pack = await _search(
                service.retrieval,
                query="query-alias",
                strategy=RagStrategy.HYBRID,
                limit=5,
                project="omx-agent-adapter",
            )
            assert hybrid_pack.effective_strategy is RagStrategy.HYBRID
            assert hybrid_pack.warnings == ()
            assert "obsidian:semantic_target_note" in [
                match.context.id for match in hybrid_pack.matches
            ]

            vector_pack = await _search(
                service.retrieval,
                query="query-alias",
                strategy=RagStrategy.VECTOR_ONLY,
                limit=5,
                project="omx-agent-adapter",
            )
            assert vector_pack.effective_strategy is RagStrategy.VECTOR_ONLY
            assert vector_pack.warnings == ()
            assert [match.context.id for match in vector_pack.matches] == [
                "obsidian:semantic_target_note"
            ]

    anyio.run(scenario)


def test_implementation_history_legacy_kind_does_not_break_context_search(
    tmp_path: Path,
) -> None:
    """A non-Context implementation kind must map safely instead of failing recall."""

    async def scenario() -> tuple[list[str], list[ContextKind]]:
        async with (
            _temporary_database(tmp_path / "implementation-history-rag.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Graph-aware Context Retrieval",
                    body=(
                        "# Graph-aware Context Retrieval\n\n"
                        "implementation-history-recall-regression-token"
                    ),
                    alexandria_type=AlexandriaNoteType.IMPLEMENTATION_HISTORY,
                    note_id="implementation_history_recall_regression",
                    project="heterarchy-alexandria",
                    source="test",
                    frontmatter={
                        "scope": "PROJECT",
                        "kind": "IMPLEMENTATION",
                        "context_kind": "IMPLEMENTATION",
                    },
                ),
            )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
            )
            pack = await _search(
                service.retrieval,
                query="implementation-history-recall-regression-token",
                strategy=RagStrategy.FTS_ONLY,
                limit=5,
                project="heterarchy-alexandria",
            )
            return (
                [match.context.id for match in pack.matches],
                [match.context.kind for match in pack.matches],
            )

    context_ids, kinds = anyio.run(scenario)

    assert context_ids == ["obsidian:implementation_history_recall_regression"]
    assert kinds == [ContextKind.MEMORY]


def test_postgres_multi_variant_fts_single_query_and_ops_embedding_exclusion(
    tmp_path: Path,
) -> None:
    """Batched FTS variants run in 1 SQL query and _Ops/ chunks never enter embedding status."""

    async def scenario() -> None:
        provider = KeywordEmbeddingProvider()
        fingerprint_key = provider.fingerprint().key()
        async with (
            _temporary_database(tmp_path / "batch-fts-ops.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="검색 품질 아키텍처",
                    body="# 검색 품질\n\n검색 품질 랭킹 계약 문서.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="korean_fts_target",
                    project="heterarchy-alexandria",
                    status="active",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Root Operational Log",
                    body="# Operational\n\n비소환 운영 로그.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ops_root_noise",
                    relative_path="_Ops/Logs/ops_root_noise.md",
                    project="heterarchy-alexandria",
                    status="active",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await save_note(
                obsidian_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Prefixed Operational Report",
                    body="# Operational\n\n프리픽스 운영 리포트.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ops_prefixed_noise",
                    relative_path="Alexandria/_Ops/Reports/ops_prefixed_noise.md",
                    project="heterarchy-alexandria",
                    status="active",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await session.commit()

            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=provider,
                vector_retrieval_enabled=True,
            )
            fts_sql_statements: list[str] = []

            def record_sql(
                _conn: object,
                _cursor: object,
                statement: str,
                _parameters: object,
                _context: object,
                _executemany: bool,
            ) -> None:
                lowered = statement.casefold()
                if "to_tsquery" in lowered or "@@" in lowered:
                    fts_sql_statements.append(lowered)

            event.listen(
                database.engine.sync_engine,
                "before_cursor_execute",
                record_sql,
            )
            try:
                pack = await _search(
                    service.retrieval,
                    query="검색 품질 개선을 위해서 뭐가 있을까요?",
                    strategy=RagStrategy.FTS_ONLY,
                    limit=5,
                    project="heterarchy-alexandria",
                )
            finally:
                event.remove(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    record_sql,
                )

            assert [m.context.id for m in pack.matches] == [
                "obsidian:korean_fts_target"
            ]
            assert len(fts_sql_statements) == 1

            source = SqlAlchemyObsidianContextSearchSource(session=session)
            missing_before = await source.chunks_missing_embeddings(
                fingerprint_key=fingerprint_key,
                limit=50,
                force=True,
            )
            assert {chunk.context_id for chunk in missing_before} == {
                "obsidian:korean_fts_target"
            }

            reindex_result = await service.maintenance.reindex_embeddings(
                limit=50,
                force=True,
            )
            assert reindex_result.updated == len(missing_before)

            status_sql_statements: list[str] = []

            def record_status_sql(
                _conn: object,
                _cursor: object,
                statement: str,
                _parameters: object,
                _context: object,
                _executemany: bool,
            ) -> None:
                status_sql_statements.append(statement.casefold())

            event.listen(
                database.engine.sync_engine,
                "before_cursor_execute",
                record_status_sql,
            )
            try:
                index_state = await source.embedding_index_status(
                    fingerprint_key=fingerprint_key,
                )
                source_status = await source.embedding_source_status(
                    fingerprint_key=fingerprint_key,
                    current_fingerprint=provider.fingerprint().identity_payload(),
                )
            finally:
                event.remove(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    record_status_sql,
                )

            assert index_state is RagHealthState.HEALTHY
            assert source_status.status is RagHealthState.HEALTHY
            assert source_status.total_rows == len(missing_before)
            assert source_status.current_rows == len(missing_before)
            assert source_status.missing_rows == 0
            assert source_status.stale_rows == 0
            assert any("group by" in stmt for stmt in status_sql_statements)
            assert all("array_agg" not in stmt for stmt in status_sql_statements)
            assert all("trim(" not in stmt for stmt in status_sql_statements)

    anyio.run(scenario)


def test_obsidian_vector_recall_drops_evidence_below_the_relevance_floor(
    tmp_path: Path,
) -> None:
    """Unrelated nearest neighbours must not surface as vector evidence."""

    async def scenario() -> list[str]:
        async with (
            _temporary_database(tmp_path / "vector-floor.db") as database,
            database.session() as session,
        ):
            obsidian_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(tmp_path / "vault"),
            )
            provider = KeywordEmbeddingProvider()
            for note_id, token in (
                ("target", "semantic-target"),
                ("noise", "distractor"),
            ):
                await save_note(
                    obsidian_service.notes,
                    build(
                        ObsidianSaveNote,
                        title=f"Floor {note_id}",
                        body=f"# Floor {note_id}\n\n{token}",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        note_id=note_id,
                        frontmatter={"scope": "GLOBAL"},
                    ),
                )
            service = create_context_services(
                retrieval_kernel_provider=create_native_context_retrieval_kernel_provider(),
                session=session,
                embedding_provider=provider,
                vector_retrieval_enabled=True,
            )
            await service.maintenance.reindex_embeddings(limit=50, force=True)
            await session.commit()
            pack = await _search(
                service.retrieval,
                query="query-alias",
                strategy=RagStrategy.VECTOR_ONLY,
                limit=5,
            )
            return [match.context.id for match in pack.matches]

    assert anyio.run(scenario) == ["obsidian:target"]
