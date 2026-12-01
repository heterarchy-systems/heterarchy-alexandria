"""HTTP request-body schema and JSON-mode boundary evidence."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

from dependency_injector import providers
from fastapi.testclient import TestClient

from app.main import app
from app.memory.domain.contracts.recall_contracts import RecallRequest
from app.memory.domain.entities.recall import RecallResult, RecallTrace
from app.memory.domain.event_enum.context_enums import (
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.recall_enums import RecallOutcome, RecallScopeMode

_HIGH_LEVEL_POST_PATHS: Final[tuple[str, ...]] = (
    "/memory/recall",
    "/obsidian/verified-upsert",
    "/obsidian/verified-upsert/verify",
    "/obsidian/notes/relate",
    "/obsidian/managed-specs/execute",
)


class _RecallHttpFake:
    """Typed recall collaborator proving a valid body reaches application code."""

    def __init__(self) -> None:
        self.requests: list[RecallRequest] = []

    async def recall(self, request: RecallRequest) -> RecallResult:
        self.requests.append(request)
        return RecallResult(
            query=request.query,
            scope_mode=RecallScopeMode.AUTO,
            recall_scopes=(ContextScope.GLOBAL,),
            effective_strategy=RagStrategy.AUTO,
            outcome=RecallOutcome.SEARCH_EXHAUSTED,
            warnings=(),
            matches=(),
            context_pack="# Alexandria Context Pack\n",
            trace=RecallTrace(
                stages=(),
                skipped_scopes=(),
                fallback_expansion=(),
                degraded_subsystems=(),
                outcome=RecallOutcome.SEARCH_EXHAUSTED,
                confidence=0.0,
                search_call_count=0,
            ),
        )


def _resolved_request_schema(path: str) -> dict[str, object]:
    """Resolve one route's application/json request schema from OpenAPI."""
    openapi = app.openapi()
    body = openapi["paths"][path]["post"]["requestBody"]
    schema = body["content"]["application/json"]["schema"]
    if "$ref" not in schema:
        return schema
    component_name = schema["$ref"].rsplit("/", maxsplit=1)[-1]
    return openapi["components"]["schemas"][component_name]


def test_all_agent_facing_composites_publish_json_request_bodies() -> None:
    """OpenAPI exposes every high-level HTTP input, including root unions."""
    openapi = app.openapi()

    for path in _HIGH_LEVEL_POST_PATHS:
        operation = openapi["paths"][path]["post"]
        assert "requestBody" in operation
        assert "application/json" in operation["requestBody"]["content"]
        assert _resolved_request_schema(path)

    schema = _resolved_request_schema("/obsidian/managed-specs/execute")
    discriminator = schema.get("discriminator")
    assert isinstance(discriminator, dict)
    mapping = discriminator.get("mapping")
    assert isinstance(mapping, dict)
    assert discriminator.get("propertyName") == "operation"
    assert set(mapping) == {"prepare", "complete"}


def test_recall_json_timestamps_reach_typed_application_requests() -> None:
    """JSON timestamps remain accepted while nested schemas stay strict."""
    recall_fake = _RecallHttpFake()
    with (
        app.state.container.recall_service.override(providers.Object(recall_fake)),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        recall_response = client.post(
            "/memory/recall",
            json={
                "query": "historical decision",
                "as_of": "2026-09-08T00:00:00Z",
            },
        )

    assert recall_response.status_code == 200, recall_response.text
    assert recall_fake.requests[0].as_of == datetime(2026, 9, 8, tzinfo=UTC)


def test_high_level_http_bodies_reject_extra_fields_and_invalid_hash() -> None:
    """Boundary migration preserves strict rejection before application effects."""
    with TestClient(app, raise_server_exceptions=False) as client:
        extra = client.post(
            "/memory/recall",
            json={"query": "query", "unexpected": True},
        )
        invalid_hash = client.post(
            "/obsidian/notes/relate",
            json={
                "source_note_id": "source",
                "target_note_id": "target",
                "relation": "contains",
                "idempotency_key": "invalid-hash",
                "expected_source_hash": "g" * 64,
            },
        )

    assert extra.status_code == 422, extra.text
    assert invalid_hash.status_code == 422, invalid_hash.text
