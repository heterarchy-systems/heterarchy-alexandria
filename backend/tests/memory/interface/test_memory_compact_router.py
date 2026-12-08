"""Memory Compact router contract tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.memory.compact_source_fixture import DeterministicCompactSourceReader
from tests.shared.provider_overrides import override_library_provider

from app import cli
from app.main import app
from app.memory.application.memory_compacts.lifecycle.current_compact_gates import (
    rag_recovery_tools,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.domain.entities.context_read_models import RagDependencyHealth
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryStewardReadinessWarningCode,
)
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.shared.types.extra_types import JSONObject


def _open_service(
    vault_path: Path,
    source_hashes: dict[str, str] | None = None,
) -> MemoryCompactService:
    return MemoryCompactService(
        repository=ObsidianMemoryCompactRepository(
            vault_path=vault_path,
            relative_dir="Alexandria/Memory Compacts",
        ),
        source_reader=DeterministicCompactSourceReader(
            {"ctx-hash": "hash-before", **(source_hashes or {})}
        ),
    )


def _compact_note_path(vault_path: Path, compact_id: str) -> Path:
    notes_dir = vault_path / "Alexandria" / "Memory Compacts"
    matches = list(notes_dir.rglob(f"{compact_id}.md"))
    assert len(matches) == 1
    return matches[0]


def _compact_body(covered_from: str, covered_to: str) -> str:
    return f"""## Durable Decisions
- Keep this compact as the current project summary.

## Current State
- Durable Memory Compact is current, scoped, and ready for follow-up work.

## Risks and Blockers
- No active blockers; validation risk is tracked through source refs.

## Next Actions
- Continue from this compact.

## Coverage
- covered_from: {covered_from}
- covered_to: {covered_to}
- project: heterarchy-alexandria

## Evidence Summary
- Context source supports the compact claims.
"""


def _payload(
    status: str = "CURRENT",
    *,
    covered_from: str = "2026-05-01T00:00:00Z",
    covered_to: str = "2026-05-10T00:00:00Z",
    source_id: str = "ctx-1",
) -> JSONObject:
    return {
        "project": "heterarchy-alexandria",
        "covered_from": covered_from,
        "covered_to": covered_to,
        "markdown_body": _compact_body(covered_from, covered_to),
        "status": status,
        "source_refs": [
            {
                "source_type": "CONTEXT",
                "source_id": source_id,
                "title": "Context source",
                "detail_path": f"/memory/contexts/{source_id}",
            }
        ],
    }


class _FakeContextService:
    def __init__(
        self, embedding: RagHealthState, *, warnings: list[str] | None = None
    ) -> None:
        self._embedding = embedding
        self._warnings = [] if warnings is None else warnings

    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        return RagDependencyHealth(
            fts=RagHealthState.HEALTHY,
            vector=RagHealthState.HEALTHY,
            embedding=self._embedding,
            default_strategy=(
                RagStrategy.HYBRID
                if self._embedding is RagHealthState.HEALTHY
                else RagStrategy.FTS_ONLY
            ),
            model_name="test-model",
            dimensions=3,
            fingerprint={"provider": "test"},
            warnings=self._warnings,
        )


class _FailingContextService:
    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        raise RuntimeError("rag status failed")


def test_memory_compact_api_exposes_current_lifecycle_and_dedupe_marker(
    tmp_path: Path,
) -> None:
    """Memory Compact API exposes create/current/get/list lifecycle and dedupe marker."""
    service = _open_service(tmp_path / "vault")
    with (
        override_library_provider("memory_compact_service", service),
        override_library_provider(
            "context_maintenance_service", _FakeContextService(RagHealthState.HEALTHY)
        ),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        create_response = client.post("/memory/compacts", json=_payload())
        compact_id = create_response.json()["id"]
        duplicate_response = client.post("/memory/compacts", json=_payload())
        note_path = _compact_note_path(tmp_path / "vault", compact_id)
        current_response = client.get(
            "/memory/compacts/current", params={"project": "heterarchy-alexandria"}
        )
        get_response = client.get(f"/memory/compacts/{compact_id}")
        list_response = client.get(
            "/memory/compacts", params={"project": "heterarchy-alexandria"}
        )

    assert create_response.status_code == 201
    assert create_response.json()["status"] == "CURRENT"
    assert create_response.json()["deduplicated"] is False
    assert create_response.json()["rag_gate"]["gate_status"] == "passed"
    assert duplicate_response.status_code == 201
    assert duplicate_response.json()["id"] == compact_id
    assert duplicate_response.json()["deduplicated"] is True
    assert current_response.status_code == 200
    current_payload = current_response.json()
    assert current_payload["id"] == compact_id
    assert current_payload["review_verdict"] == "pass"
    assert current_payload["review_max_score"] == 20
    assert get_response.status_code == 200
    assert get_response.json()["markdown_body"].startswith("## Durable Decisions")
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 1
    assert note_path.exists()


@pytest.mark.parametrize(
    ("mutate_timestamp", "max_age_days", "expected_warning"),
    [
        ("stale", 30, "current_memory_compact_stale"),
        ("missing", 365_000, "current_memory_compact_timestamp_missing"),
    ],
)
def test_current_memory_compact_response_freshness_warnings(
    tmp_path: Path,
    mutate_timestamp: str,
    max_age_days: int,
    expected_warning: str,
) -> None:
    """Stale or timestamp-missing CURRENT notes remain readable with warning reasons."""
    service = _open_service(tmp_path / "vault")
    with (
        override_library_provider("memory_compact_service", service),
        override_library_provider(
            "context_maintenance_service", _FakeContextService(RagHealthState.HEALTHY)
        ),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        create_response = client.post("/memory/compacts", json=_payload())
        compact_id = create_response.json()["id"]
        note_path = _compact_note_path(tmp_path / "vault", compact_id)
        note = note_path.read_text(encoding="utf-8")
        if mutate_timestamp == "stale":
            note = note.replace(
                create_response.json()["updated_at"],
                "2000-01-01T00:00:00+00:00",
            ).replace(
                create_response.json()["reviewed_at"],
                "2000-01-01T00:00:00+00:00",
            )
        else:
            note = "\n".join(
                line
                for line in note.splitlines()
                if not line.startswith("updated_at:")
                and not line.startswith("reviewed_at:")
            )
        note_path.write_text(note, encoding="utf-8")

        current_response = client.get(
            "/memory/compacts/current",
            params={
                "project": "heterarchy-alexandria",
                "max_compact_age_days": max_age_days,
            },
        )

    assert current_response.status_code == 200
    assert current_response.json()["warnings"] == [expected_warning]


def test_memory_compact_api_reviews_quality_rubric_and_filters_by_dates(
    tmp_path: Path,
) -> None:
    """Review endpoint exposes rubric output and list endpoint filters by coverage overlap."""
    service = _open_service(
        tmp_path / "vault",
        source_hashes={"ctx-hash": "hash-after"},
    )
    payload = _payload(
        "DRAFT",
        covered_from="2026-05-01T00:00:00Z",
        covered_to="2026-05-10T00:00:00Z",
    )
    payload["source_refs"] = [
        {
            "source_type": "CONTEXT",
            "source_id": "ctx-hash",
            "title": "Context source",
            "detail_path": "/memory/contexts/ctx-hash",
            "source_hash": "hash-before",
        }
    ]
    with (
        override_library_provider("memory_compact_service", service),
        override_library_provider(
            "context_maintenance_service", _FakeContextService(RagHealthState.HEALTHY)
        ),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        may_response = client.post("/memory/compacts", json=payload)
        compact_id = may_response.json()["id"]
        review_response = client.post(f"/memory/compacts/{compact_id}/review")
        client.post(
            "/memory/compacts",
            json=_payload(
                "DRAFT",
                covered_from="2026-06-01T00:00:00Z",
                covered_to="2026-06-10T00:00:00Z",
                source_id="ctx-june",
            ),
        )
        coverage_response = client.get(
            "/memory/compacts",
            params={
                "project": "heterarchy-alexandria",
                "covered_after": "2026-05-05T00:00:00Z",
                "covered_before": "2026-05-06T23:59:59Z",
            },
        )
        naive_response = client.get(
            "/memory/compacts",
            params={"covered_after": "2026-05-05T00:00:00"},
        )

    review_body = review_response.json()
    assert review_response.status_code == 200
    assert review_body["verdict"] == "blocked"
    assert review_body["stale_reasons"] == ["source_hash_mismatch:ctx-hash"]
    assert coverage_response.status_code == 200
    assert [item["id"] for item in coverage_response.json()["items"]] == [compact_id]
    assert naive_response.status_code == 422


@pytest.mark.parametrize(
    ("bad_field", "bad_value"),
    [
        ("covered_from", 123),
        (
            "source_refs",
            [
                {
                    "source_type": "   ",
                    "source_id": "ctx-blank",
                    "title": "Context source",
                    "detail_path": "/memory/contexts/ctx-blank",
                }
            ],
        ),
    ],
)
def test_memory_compact_api_rejects_invalid_http_payloads(
    tmp_path: Path,
    bad_field: str,
    bad_value: object,
) -> None:
    """HTTP schema validation rejects non-ISO datetimes and blank source-ref fields."""
    service = _open_service(tmp_path / "vault")
    payload = _payload("DRAFT")
    payload[bad_field] = bad_value  # type: ignore[assignment]
    with (
        override_library_provider("memory_compact_service", service),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        response = client.post("/memory/compacts", json=payload)
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("operation", "context_service", "expected_component", "expected_tool"),
    [
        (
            "create",
            _FakeContextService(RagHealthState.REINDEX_REQUIRED),
            "rag_embedding_reindex_required",
            "heterarchy-alexandria ops reindex",
        ),
        (
            "create",
            _FailingContextService(),
            "rag_status_unavailable",
            "heterarchy-alexandria ops rag-status",
        ),
        (
            "create",
            _FakeContextService(
                RagHealthState.HEALTHY,
                warnings=["Vector retrieval degraded."],
            ),
            "rag_status_warnings_present",
            "heterarchy-alexandria ops rag-status",
        ),
        (
            "mark_current",
            _FakeContextService(RagHealthState.REINDEX_REQUIRED),
            "rag_embedding_reindex_required",
            "heterarchy-alexandria ops reindex",
        ),
        (
            "mark_current",
            _FailingContextService(),
            "rag_status_unavailable",
            "heterarchy-alexandria ops rag-status",
        ),
    ],
)
def test_current_compact_routes_fail_closed_on_unhealthy_rag_gate(
    tmp_path: Path,
    operation: str,
    context_service: object,
    expected_component: str,
    expected_tool: str,
) -> None:
    """CURRENT create and mark-current routes fail closed when the RAG gate is not green."""
    service = _open_service(tmp_path / "vault")
    with (
        override_library_provider("memory_compact_service", service),
        override_library_provider("context_maintenance_service", context_service),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        if operation == "create":
            response = client.post("/memory/compacts", json=_payload("CURRENT"))
        else:
            draft = client.post("/memory/compacts", json=_payload("DRAFT")).json()
            response = client.post(f"/memory/compacts/{draft['id']}/mark-current")

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["error"] == "blocked_by_rag_health"
    assert detail["gate_status"] == "blocked"
    assert detail["components"] == [expected_component]
    assert detail["recommended_recovery_tools"] == [expected_tool]


def test_mark_current_route_promotes_when_rag_healthy(tmp_path: Path) -> None:
    """mark-current promotes a reviewed draft and attaches passed RAG gate evidence."""
    service = _open_service(tmp_path / "vault")
    with (
        override_library_provider("memory_compact_service", service),
        override_library_provider(
            "context_maintenance_service", _FakeContextService(RagHealthState.HEALTHY)
        ),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        draft = client.post("/memory/compacts", json=_payload("DRAFT")).json()
        promoted = client.post(f"/memory/compacts/{draft['id']}/mark-current")

    assert promoted.status_code == 200
    assert promoted.json()["status"] == "CURRENT"
    assert promoted.json()["rag_gate"]["gate_status"] == "passed"


@pytest.mark.parametrize(
    ("blockers", "expected"),
    [
        (
            [MemoryStewardReadinessWarningCode.RAG_EMBEDDING_REINDEX_REQUIRED.value],
            ("heterarchy-alexandria ops reindex",),
        ),
        (
            [MemoryStewardReadinessWarningCode.RAG_FTS_NOT_HEALTHY.value],
            ("heterarchy-alexandria ops rag-status",),
        ),
        (
            [
                MemoryStewardReadinessWarningCode.RAG_EMBEDDING_REINDEX_REQUIRED.value,
                MemoryStewardReadinessWarningCode.RAG_FTS_NOT_HEALTHY.value,
            ],
            (
                "heterarchy-alexandria ops reindex",
                "heterarchy-alexandria ops rag-status",
            ),
        ),
        ([], ("heterarchy-alexandria ops rag-status",)),
    ],
)
def test_rag_gate_recommends_only_registered_mcp_tools(
    blockers: list[str],
    expected: tuple[str, ...],
) -> None:
    """Recovery advice in the HTTP gate detail must name valid live CLI commands."""
    commands = rag_recovery_tools(tuple(blockers))

    assert commands == expected
    for command in commands:
        parts = command.split()
        assert parts[0] == "heterarchy-alexandria"
        assert cli.main([*parts[1:], "--help"]) == 0
