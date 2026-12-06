"""In-process MemoryStewardCompactService readiness and refresh tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from fastapi import HTTPException
from tests.memory.compact_source_fixture import DeterministicCompactSourceReader

from app.memory.application.contexts.records.context_service_ports import (
    ContextReadinessPort,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.domain.entities.context_read_models import RagDependencyHealth
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.memory.domain.repositories.memory_compacts.memory_compact_repository_contracts import (
    MemoryCompactCreate,
    MemoryCompactSourceRefCreate,
)
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.operations.application.steward.memory_steward_compact_refresh import (
    refresh_compact_payload,
)
from app.operations.application.steward.memory_steward_compact_service import (
    MemoryStewardCompactService,
)
from app.operations.interface.routers.operational_readiness_router import (
    memory_steward_refresh_current_compact,
)
from app.operations.interface.schemas.operations.steward.memory_steward_compact_schema import (
    CompactSourceRefPayload,
    MemoryStewardCompactRefreshRequest,
    RagStatusPayload,
    ReadinessSummaryPayload,
)
from app.shared.exceptions.memory_compact_exceptions import MemoryCompactValidationError


class _StubContextReadiness(ContextReadinessPort):
    def __init__(
        self,
        *,
        fts: RagHealthState = RagHealthState.HEALTHY,
        vector: RagHealthState = RagHealthState.HEALTHY,
        embedding: RagHealthState = RagHealthState.HEALTHY,
        warnings: tuple[str, ...] = (),
        fail_message: str | None = None,
    ) -> None:
        self._fts = fts
        self._vector = vector
        self._embedding = embedding
        self._warnings = warnings
        self._fail_message = fail_message

    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        if self._fail_message is not None:
            raise RuntimeError(self._fail_message)
        return RagDependencyHealth(
            fts=self._fts,
            vector=self._vector,
            embedding=self._embedding,
            default_strategy=RagStrategy.HYBRID,
            model_name="stub-embedding",
            dimensions=8,
            fingerprint={"provider": "stub"},
            warnings=self._warnings,
        )


def _valid_compact_body(project: str = "heterarchy-alexandria") -> str:
    draft = refresh_compact_payload(
        project=project,
        readiness=ReadinessSummaryPayload(
            ready=False,
            status="needs_attention",
            rag=RagStatusPayload(
                fts="HEALTHY",
                vector="HEALTHY",
                embedding="HEALTHY",
            ),
            warnings=("current_memory_compact_missing",),
        ),
        covered_to="2026-07-15T00:00:00Z",
        source_refs=(
            CompactSourceRefPayload(
                source_type="obsidian_note",
                source_id="source-1",
                title="Canonical architecture note",
                detail_path="/obsidian/notes/source-1",
            ),
        ),
    )
    return draft.markdown_body


def _service(
    tmp_path: Path,
    *,
    readiness_port: ContextReadinessPort | None = None,
    sources: dict[str, str] | None = None,
) -> tuple[MemoryStewardCompactService, MemoryCompactService]:
    compact_service = MemoryCompactService(
        repository=ObsidianMemoryCompactRepository(
            vault_path=tmp_path / "vault",
            relative_dir="Alexandria/Memory Compacts",
        ),
        source_reader=DeterministicCompactSourceReader(
            sources
            if sources is not None
            else {
                "source-1": "evidence-v1",
                "rag-status": "rag-ok",
                "memory-compact-current": "compact-ok",
                "readiness-refresh-2026-07-15T00:00:00Z": "refresh-snapshot",
            }
        ),
    )
    steward = MemoryStewardCompactService(
        context_readiness=readiness_port or _StubContextReadiness(),
        compact_service=compact_service,
    )
    return steward, compact_service


def test_steward_compact_service_reports_missing_then_refreshes_to_ready(
    tmp_path: Path,
) -> None:
    """In-process Steward should detect missing CURRENT compact and promote one cleanly."""

    async def scenario() -> tuple[dict[str, object], dict[str, object]]:
        steward, _ = _service(tmp_path)
        initial = await steward.readiness(project="heterarchy-alexandria")
        refreshed = await steward.refresh_current_compact(
            project="heterarchy-alexandria",
            apply=True,
            covered_to="2026-07-15T00:00:00Z",
        )
        return (
            initial.model_dump(mode="json"),
            refreshed.model_dump(mode="json"),
        )

    initial_payload, refreshed_payload = anyio.run(scenario)

    assert initial_payload["ready"] is False
    assert initial_payload["warnings"] == ["current_memory_compact_missing"]
    assert refreshed_payload["status"] == "refreshed"
    created = refreshed_payload["created"]
    assert isinstance(created, dict)
    assert created["status"] == "CURRENT"
    post_readiness = refreshed_payload["post_refresh_readiness"]
    assert isinstance(post_readiness, dict)
    assert post_readiness["ready"] is True
    assert post_readiness["warnings"] == []


def test_steward_compact_service_blocks_apply_when_rag_unhealthy_or_unavailable(
    tmp_path: Path,
) -> None:
    """Refresh apply must fail closed when RAG vector health or status lookup fails."""

    async def scenario() -> tuple[dict[str, object], dict[str, object]]:
        degraded_steward, _ = _service(
            tmp_path / "degraded",
            readiness_port=_StubContextReadiness(
                embedding=RagHealthState.REINDEX_REQUIRED
            ),
        )
        unavailable_steward, _ = _service(
            tmp_path / "unavailable",
            readiness_port=_StubContextReadiness(fail_message="pg pool down"),
        )
        degraded = await degraded_steward.refresh_current_compact(
            project="heterarchy-alexandria",
            apply=True,
            force=True,
            covered_to="2026-07-15T00:00:00Z",
        )
        unavailable = await unavailable_steward.readiness(
            project="heterarchy-alexandria"
        )
        return (
            degraded.model_dump(mode="json"),
            unavailable.model_dump(mode="json"),
        )

    degraded_payload, unavailable_payload = anyio.run(scenario)

    assert degraded_payload["status"] == "blocked_by_rag_health"
    assert degraded_payload["created"] is None
    assert degraded_payload["blocked_reasons"] == ["rag_embedding_not_healthy"]
    assert unavailable_payload["ready"] is False
    assert unavailable_payload["warnings"] == ["rag_status_unavailable"]


def test_steward_compact_service_blocks_current_apply_on_source_drift_but_allows_draft(
    tmp_path: Path,
) -> None:
    """Source drift blocks direct CURRENT apply while allowing a repair DRAFT."""

    async def scenario() -> tuple[dict[str, object], dict[str, object]]:
        _, compact_service = _service(
            tmp_path,
            sources={
                "source-1": "evidence-v1",
                "rag-status": "rag-ok",
                "memory-compact-current": "compact-ok",
            },
        )
        created = await compact_service.create(
            MemoryCompactCreate(
                project="heterarchy-alexandria",
                covered_from=datetime(2026, 7, 1, tzinfo=UTC),
                covered_to=datetime(2026, 7, 15, tzinfo=UTC),
                markdown_body=_valid_compact_body(),
                status=MemoryCompactStatus.CURRENT,
                source_refs=[
                    MemoryCompactSourceRefCreate(
                        source_type="obsidian_note",
                        source_id="source-1",
                        title="Canonical architecture note",
                        detail_path="/obsidian/notes/source-1",
                    )
                ],
            )
        )
        # Rebind reader without source-1 so CURRENT review is blocked.
        drifted_steward, _ = _service(
            tmp_path,
            sources={
                "rag-status": "rag-ok",
                "memory-compact-current": "compact-ok",
                created.id: "compact-current-snapshot",
            },
        )

        blocked = await drifted_steward.refresh_current_compact(
            project="heterarchy-alexandria",
            apply=True,
            covered_to="2099-01-01T00:00:00Z",
        )
        draft_repair = await drifted_steward.refresh_current_compact(
            project="heterarchy-alexandria",
            apply=True,
            draft_only=True,
            covered_to="2099-01-01T00:00:00Z",
        )
        return (
            blocked.model_dump(mode="json"),
            draft_repair.model_dump(mode="json"),
        )

    blocked_payload, draft_payload = anyio.run(scenario)

    assert blocked_payload["status"] == "blocked_by_compact_review"
    assert blocked_payload["created"] is None
    assert draft_payload["status"] == "draft_created"
    draft_created = draft_payload["created"]
    assert isinstance(draft_created, dict)
    assert draft_created["status"] == "DRAFT"


def test_steward_compact_service_rejects_invalid_covered_to_as_400_validation_error(
    tmp_path: Path,
) -> None:
    """Invalid ISO covered_to raises MemoryCompactValidationError and maps to HTTP 400."""

    async def scenario() -> int:
        steward, _ = _service(tmp_path)
        with pytest.raises(
            MemoryCompactValidationError,
            match="Invalid ISO-8601 timestamp: not-a-timestamp",
        ):
            await steward.refresh_current_compact(
                project="heterarchy-alexandria",
                apply=True,
                covered_to="not-a-timestamp",
            )
        with pytest.raises(HTTPException) as exc_info:
            await memory_steward_refresh_current_compact(
                request=MemoryStewardCompactRefreshRequest(
                    project="heterarchy-alexandria",
                    apply=True,
                    covered_to="not-a-timestamp",
                ),
                service=steward,
            )
        return exc_info.value.status_code

    assert anyio.run(scenario) == 400
