"""MCP server tests for HTTP-only Alexandria tools."""

from __future__ import annotations

from collections.abc import Awaitable
from inspect import iscoroutinefunction

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp_types import Tool
from tests.config_test_data import application_container
from tests.mcp.client_helpers import make_mcp_client as _client

from app.main import app as default_app, create_app
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.server_runtime import (
    DEFAULT_MCP_TRANSPORT_HOST,
    build_mcp_server,
    mcp_transport_security,
)
from app.mcp_server.tools.contexts.context_backend_gateway import (
    alexandria_archive_context,
    alexandria_rag_status,
    alexandria_search,
    alexandria_supersede_context,
)
from app.mcp_server.tools.memory_compacts.memory_compact_tools import (
    alexandria_create_memory_compact,
    alexandria_get_current_memory_compact,
    alexandria_get_memory_compact,
    alexandria_list_memory_compact_artifacts,
    alexandria_review_memory_compact,
)
from app.mcp_server.tools.memory_compacts.memory_steward_readiness_tools import (
    alexandria_memory_steward_readiness,
    alexandria_memory_steward_refresh_current_compact,
)
from app.mcp_server.tools.obsidian.obsidian_backend_gateway import (
    ObsidianNoteBatchGateway,
    ObsidianNoteReadGateway,
    ObsidianNoteWriteGateway,
)
from app.mcp_server.tools.obsidian.vault_maintenance_backend_gateway import (
    alexandria_get_graph_build_status,
    alexandria_get_graph_projection_status,
    alexandria_rebuild_graph_projection,
    alexandria_rebuild_note_graph,
    alexandria_reindex_vault,
    alexandria_validate_note_links,
    alexandria_vault_apply_moves,
    alexandria_vault_inventory,
    alexandria_vault_move_plan,
    alexandria_vault_path_search,
)
from app.mcp_server.tools.operations.operations_backend_gateway import (
    alexandria_operational_readiness,
    alexandria_recover,
    alexandria_recovery_run_status,
)
from app.mcp_server.toolset_revision import (
    TOOLSET_REVISION_META_KEY,
    compute_toolset_revision,
)
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    MemoryFunction,
    RagStrategy,
)
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryCompactStatus,
)
from app.memory.interface.schemas.context.context_search_schema import (
    ContextSearchRequest,
)
from app.platform.config.mcp_config import McpApiConfig
from app.shared.serialization.orjson_codec import dumps_json, loads_json
from app.shared.types.extra_types import JSONValue

RecordedCall = httpx.Request
_ROUTER_PACKAGES = [
    "app.connections.interface.routers",
    "app.memory.interface.routers",
    "app.obsidian.interface.routers",
    "app.operations.interface.routers",
]


def _client_with_payload(
    response_payload: JSONValue,
) -> tuple[AlexandriaApiClient, list[RecordedCall]]:
    calls: list[RecordedCall] = []

    async def fake_transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=dumps_json(response_payload))

    client = AlexandriaApiClient(
        McpApiConfig(
            base_url="http://backend:8000",
            timeout=12.0,
        ),
        transport=httpx.MockTransport(fake_transport),
    )
    return client, calls


async def _await_json(awaitable: Awaitable[JSONValue]) -> JSONValue:
    result = await awaitable
    return result


def _run_json(awaitable: Awaitable[JSONValue]) -> JSONValue:
    result = anyio.run(_await_json, awaitable)
    return result


def test_mcp_vault_search_compacts_and_deduplicates_note_hits() -> None:
    """Vault search should return one metadata-only hit per note."""
    client, _ = _client_with_payload(
        {
            "items": [
                {
                    "note": {
                        "id": "note-1",
                        "alexandria_type": "context",
                        "path": "Contexts/Projects/One.md",
                        "title": "One",
                        "status": "active",
                        "tags": ["search"],
                        "project": "heterarchy-alexandria",
                        "content_hash": "a" * 64,
                        "index_status": "indexed",
                        "wikilink": "[[Contexts/Projects/One]]",
                        "body": "full markdown body must not cross the MCP boundary",
                        "frontmatter": {"large": "payload"},
                    },
                    "excerpt": "best matching excerpt",
                    "score": 0.9,
                    "chunk_id": "chunk-1",
                    "heading_path": "Summary",
                },
                {
                    "note": {
                        "id": "note-1",
                        "alexandria_type": "context",
                        "path": "Contexts/Projects/One.md",
                        "title": "One",
                        "status": "active",
                        "tags": ["search"],
                        "project": "heterarchy-alexandria",
                        "content_hash": "a" * 64,
                        "index_status": "indexed",
                    },
                    "excerpt": "lower ranked duplicate chunk",
                    "score": 0.7,
                    "chunk_id": "chunk-2",
                    "heading_path": "Details",
                },
            ],
            "total": 2,
        }
    )

    response = _run_json(
        ObsidianNoteBatchGateway.search_vault(client, query="one", limit=5)
    )

    assert response == {
        "items": [
            {
                "note": {
                    "note_id": "note-1",
                    "alexandria_type": "context",
                    "path": "Contexts/Projects/One.md",
                    "title": "One",
                    "status": "active",
                    "tags": ["search"],
                    "project": "heterarchy-alexandria",
                    "content_hash": "a" * 64,
                    "index_status": "indexed",
                    "wikilink": "[[Contexts/Projects/One]]",
                },
                "excerpt": "best matching excerpt",
                "score": 0.9,
                "chunk_id": "chunk-1",
                "heading_path": "Summary",
            }
        ],
        "total": 1,
    }


def test_mcp_backend_tool_gateway_are_async_http_boundaries() -> None:
    """Public MCP HTTP gateways should remain async boundaries."""
    async_tools = [
        alexandria_search,
        ObsidianNoteBatchGateway.search_vault,
        alexandria_archive_context,
        alexandria_rag_status,
        ObsidianNoteReadGateway.read_note,
        ObsidianNoteReadGateway.get_related_notes,
        alexandria_reindex_vault,
        alexandria_get_graph_projection_status,
        alexandria_rebuild_graph_projection,
        alexandria_get_graph_build_status,
        alexandria_validate_note_links,
        alexandria_operational_readiness,
        alexandria_recover,
        alexandria_recovery_run_status,
        alexandria_vault_inventory,
        alexandria_vault_path_search,
        alexandria_vault_move_plan,
        alexandria_vault_apply_moves,
        alexandria_list_memory_compact_artifacts,
        alexandria_get_current_memory_compact,
        alexandria_create_memory_compact,
        alexandria_get_memory_compact,
        alexandria_review_memory_compact,
    ]

    assert all(iscoroutinefunction(tool) for tool in async_tools)


def test_mcp_client_sends_backend_http_without_custom_auth_headers() -> None:
    """MCP client should call the backend URL without custom auth headers."""
    client, calls = _client()

    payload = _run_json(
        alexandria_search(
            client,
            ContextSearchRequest(
                query="context recall", limit=3, strategy=RagStrategy.FTS_ONLY
            ),
        )
    )

    request = calls[0]
    request_body = loads_json(request.content or b"{}")
    assert payload == {"ok": True}
    assert request.method == "POST"
    assert str(request.url) == "http://backend:8000/memory/contexts/retrieval/search"
    assert request.headers["accept"] == "application/json"
    assert request.headers["content-type"] == "application/json"
    assert "authorization" not in request.headers
    assert "x-alexandria-operator-key" not in request.headers
    assert request_body == {
        "query": "context recall",
        "strategy": "FTS_ONLY",
        "limit": 3,
    }


def test_mcp_search_forwards_explicit_lifecycle_statuses() -> None:
    client, calls = _client()

    _run_json(
        alexandria_search(
            client,
            ContextSearchRequest(
                query="administrative recall",
                include_lifecycle_statuses=[
                    ContextRecallLifecycleStatus.SUPERSEDED,
                    ContextRecallLifecycleStatus.ARCHIVED,
                ],
            ),
        )
    )

    request_body = loads_json(calls[0].content or b"{}")
    assert request_body == {
        "query": "administrative recall",
        "strategy": "HYBRID",
        "limit": 5,
        "include_lifecycle_statuses": ["SUPERSEDED", "ARCHIVED"],
    }


def test_mcp_search_forwards_explicit_memory_function_preference() -> None:
    """Explicit functional-memory preference should cross MCP without becoming a filter."""
    client, calls = _client()

    _run_json(
        alexandria_search(
            client,
            ContextSearchRequest(
                query="how did we fix this before",
                prefer_memory_functions=[MemoryFunction.EXPERIENTIAL],
            ),
        )
    )

    request_body = loads_json(calls[0].content or b"{}")
    assert request_body == {
        "query": "how did we fix this before",
        "strategy": "HYBRID",
        "limit": 5,
        "prefer_memory_functions": ["EXPERIENTIAL"],
    }


def test_mcp_tools_map_to_non_destructive_backend_endpoints() -> None:
    """MCP tools should expose status/archive without deleted CRUD calls."""
    client, calls = _client()

    async def run_tools() -> None:
        await alexandria_archive_context(client, "ctx-1")
        await alexandria_rag_status(client)
        await alexandria_operational_readiness(client)
        await alexandria_recover(
            client,
            dry_run=True,
            trigger="manual",
            actor="pytest",
            idempotency_key="mcp-plan-key",
        )
        await alexandria_recover(
            client,
            dry_run=False,
            expected_plan_hash="0" * 64,
            trigger="manual",
            actor="pytest",
            idempotency_key="mcp-run-key",
        )
        await alexandria_recovery_run_status(client, "run/1")

    anyio.run(run_tools)

    methods_and_paths = [
        (request.method, str(request.url).removeprefix("http://backend:8000"))
        for request in calls
    ]
    assert methods_and_paths == [
        ("POST", "/memory/contexts/ctx-1/archive"),
        ("GET", "/memory/contexts/rag/status"),
        ("GET", "/operations/readiness"),
        ("POST", "/operations/recovery/plan"),
        ("POST", "/operations/recovery/runs"),
        ("GET", "/operations/recovery/runs/run%2F1"),
    ]
    recovery_body = loads_json(calls[3].content or b"{}")
    assert recovery_body == {
        "trigger": "manual",
        "actor": "pytest",
        "idempotency_key": "mcp-plan-key",
    }
    recovery_run_body = loads_json(calls[4].content or b"{}")
    assert recovery_run_body == {
        "trigger": "manual",
        "actor": "pytest",
        "idempotency_key": "mcp-run-key",
        "expected_plan_hash": "0" * 64,
    }
    assert all(method != "DELETE" for method, _ in methods_and_paths)


def test_mcp_recovery_run_requires_explicit_idempotency_key() -> None:
    """MCP recovery apply should fail closed before backend calls without a key."""
    client, _calls = _client()

    async def run_tool() -> None:
        await alexandria_recover(client, dry_run=False, idempotency_key=None)

    try:
        anyio.run(run_tool)
    except ValueError as exc:
        error_message = str(exc)
    else:  # pragma: no cover - failure path for the guard assertion
        raise AssertionError("alexandria_recover accepted apply without a key")

    assert error_message == "idempotency_key is required when recovery dry_run is false"


def test_mcp_recovery_apply_requires_the_preview_hash_before_backend_effects() -> None:
    """An unfenced repair never reaches the backend transport."""
    client, calls = _client()

    async def scenario():
        with pytest.raises(ValueError, match="expected_plan_hash"):
            await alexandria_recover(
                client, dry_run=False, idempotency_key="missing-preview"
            )

    anyio.run(scenario)
    assert calls == []
    assert calls == []


def test_mcp_path_parameters_are_percent_encoded() -> None:
    """MCP path arguments should remain a single backend path segment."""
    client, calls = _client()

    async def run_tools() -> None:
        await alexandria_archive_context(client, "ctx/1?archive=false")
        await alexandria_get_memory_compact(client, "compact/1#anchor")

    anyio.run(run_tools)

    paths = [str(request.url).removeprefix("http://backend:8000") for request in calls]
    assert paths == [
        "/memory/contexts/ctx%2F1%3Farchive%3Dfalse/archive",
        "/memory/compacts/compact%2F1%23anchor",
    ]


def test_memory_compact_gateway_supports_agent_reads_and_steward_primitives() -> None:
    """Compact gateway should preserve reads plus internal Steward create/review."""
    client, calls = _client()

    async def run_tools() -> None:
        await alexandria_list_memory_compact_artifacts(
            client,
            project="heterarchy-alexandria",
            status=MemoryCompactStatus.CURRENT,
            limit=3,
        )
        await alexandria_get_current_memory_compact(
            client, project="heterarchy-alexandria"
        )
        await alexandria_create_memory_compact(
            client,
            covered_from="2026-07-01T00:00:00Z",
            covered_to="2026-07-15T00:00:00Z",
            markdown_body=(
                "## Durable Decisions\n"
                "- Current compact decision.\n\n"
                "## Current State\n"
                "- Current compact state.\n\n"
                "## Risks and Blockers\n"
                "- None recorded.\n\n"
                "## Next Actions\n"
                "- Continue validation.\n\n"
                "## Coverage\n"
                "- covered_from: 2026-07-01T00:00:00Z\n"
                "- covered_to: 2026-07-15T00:00:00Z\n"
                "- project: heterarchy-alexandria\n\n"
                "## Evidence Summary\n"
                "- Source note."
            ),
            project="heterarchy-alexandria",
            status=MemoryCompactStatus.CURRENT,
            source_refs=[
                {
                    "source_type": "obsidian_note",
                    "source_id": "note-1",
                    "title": "Source note",
                    "detail_path": "/obsidian/notes/note-1",
                    "source_hash": "hash-before",
                }
            ],
        )
        await alexandria_get_memory_compact(client, "compact/1")
        await alexandria_review_memory_compact(client, "compact/1")

    anyio.run(run_tools)

    methods_and_paths = [
        (request.method, str(request.url).removeprefix("http://backend:8000"))
        for request in calls
    ]
    assert methods_and_paths == [
        (
            "GET",
            "/memory/compacts?limit=3&offset=0&project=heterarchy-alexandria&status=CURRENT",
        ),
        ("GET", "/memory/compacts/current?project=heterarchy-alexandria"),
        ("POST", "/memory/compacts"),
        ("GET", "/memory/compacts/compact%2F1"),
        ("POST", "/memory/compacts/compact%2F1/review"),
    ]
    create_body = loads_json(calls[2].content or b"{}")
    assert create_body == {
        "covered_from": "2026-07-01T00:00:00Z",
        "covered_to": "2026-07-15T00:00:00Z",
        "markdown_body": (
            "## Durable Decisions\n"
            "- Current compact decision.\n\n"
            "## Current State\n"
            "- Current compact state.\n\n"
            "## Risks and Blockers\n"
            "- None recorded.\n\n"
            "## Next Actions\n"
            "- Continue validation.\n\n"
            "## Coverage\n"
            "- covered_from: 2026-07-01T00:00:00Z\n"
            "- covered_to: 2026-07-15T00:00:00Z\n"
            "- project: heterarchy-alexandria\n\n"
            "## Evidence Summary\n"
            "- Source note."
        ),
        "project": "heterarchy-alexandria",
        "status": "CURRENT",
        "source_refs": [
            {
                "source_type": "obsidian_note",
                "source_id": "note-1",
                "title": "Source note",
                "detail_path": "/obsidian/notes/note-1",
                "source_hash": "hash-before",
            }
        ],
    }
    assert loads_json(calls[4].content or b"{}") == {}


def test_mcp_obsidian_tools_map_to_vault_endpoints() -> None:
    """Obsidian MCP tools should expose core vault maintenance, not generic delegation."""
    client, calls = _client()

    async def run_tools() -> None:
        await alexandria_reindex_vault(client)
        await ObsidianNoteBatchGateway.search_vault(
            client,
            query="canonical markdown",
            limit=2,
            alexandria_type="context",
            project="heterarchy-alexandria",
            tags=["obsidian"],
        )
        await ObsidianNoteReadGateway.read_note(client, path="Alexandria/START_HERE.md")
        await ObsidianNoteReadGateway.get_related_notes(
            client, path="Alexandria/START_HERE.md", limit=2
        )

    anyio.run(run_tools)

    methods_and_paths = [
        (request.method, str(request.url).removeprefix("http://backend:8000"))
        for request in calls
    ]
    assert methods_and_paths == [
        ("POST", "/obsidian/index/rebuild"),
        ("POST", "/obsidian/search"),
        ("GET", "/obsidian/notes/by-path?path=Alexandria%2FSTART_HERE.md"),
        (
            "GET",
            "/obsidian/notes/by-path/related?path=Alexandria%2FSTART_HERE.md&limit=2",
        ),
    ]
    assert loads_json(calls[1].content or b"{}") == {
        "query": "canonical markdown",
        "limit": 2,
        "tags": ["obsidian"],
        "alexandria_type": "context",
        "project": "heterarchy-alexandria",
    }


def test_mcp_graph_projection_tools_map_to_backend_endpoints() -> None:
    """Graph projection MCP tools should call the explicit REST endpoints."""
    client, calls = _client()

    async def run_tools() -> None:
        await alexandria_get_graph_projection_status(client)
        await alexandria_rebuild_graph_projection(client)
        await alexandria_get_graph_build_status(client)
        await alexandria_validate_note_links(
            client,
            note_id="note-1",
            path="Alexandria/Note 1.md",
            include_resolved_targets=True,
        )
        await alexandria_rebuild_note_graph(
            client,
            note_id="note-1",
            replace_existing_edges=True,
        )

    anyio.run(run_tools)

    methods_and_paths = [
        (request.method, str(request.url).removeprefix("http://backend:8000"))
        for request in calls
    ]
    assert methods_and_paths == [
        ("GET", "/obsidian/graph/projection/status"),
        ("POST", "/obsidian/graph/projection/rebuild"),
        ("GET", "/obsidian/graph/build/status"),
        (
            "GET",
            "/obsidian/graph/notes/validate-links?"
            "include_resolved_targets=True&note_id=note-1&path=Alexandria%2FNote+1.md",
        ),
        (
            "POST",
            "/obsidian/graph/notes/rebuild?replace_existing_edges=True&note_id=note-1",
        ),
    ]
    assert loads_json(calls[1].content or b"{}") == {}


def test_mcp_explicit_note_writes_map_modes_and_identity_selectors() -> None:
    """Explicit note tools should preserve their operation-specific REST contract."""
    client, calls = _client()

    async def run_tools() -> None:
        await ObsidianNoteWriteGateway.create_note(
            client,
            "Created",
            "# Created",
            "skill",
            "path",
            note_id="skill-created",
            path="Alexandria/Skills/Drafts/created.md",
        )
        await ObsidianNoteWriteGateway.update_note(
            client,
            "Updated",
            "# Updated",
            "skill",
            "note_id",
            note_id="skill-created",
            expected_content_hash="a" * 64,
        )
        await ObsidianNoteWriteGateway.upsert_note(
            client,
            "Upserted",
            "# Upserted",
            "skill",
            "path",
            path="Alexandria/Skills/Drafts/upserted.md",
            frontmatter_mode="replace_user_fields",
        )

    anyio.run(run_tools)

    assert [request.url.path for request in calls] == [
        "/obsidian/notes/create",
        "/obsidian/notes/update",
        "/obsidian/notes/upsert",
    ]
    create_body = loads_json(calls[0].content or b"{}")
    update_body = loads_json(calls[1].content or b"{}")
    upsert_body = loads_json(calls[2].content or b"{}")
    assert create_body["match_by"] == "path"
    assert create_body["id"] == "skill-created"
    assert update_body["match_by"] == "note_id"
    assert update_body["expected_content_hash"] == "a" * 64
    assert "tags" not in update_body
    assert "status" not in update_body
    assert "source" not in update_body
    assert "frontmatter" not in update_body
    assert upsert_body["frontmatter_mode"] == "replace_user_fields"


def test_mcp_report_bundle_maps_idempotency_and_verification_contract() -> None:
    """Report bundle MCP calls should forward one bounded orchestration request."""
    client, calls = _client()

    anyio.run(
        ObsidianNoteWriteGateway.upsert_report_bundle,
        client,
        "ethereum:2026-08-03",
        {
            "title": "Ethereum Source",
            "path": "Contexts/Projects/Ethereum Source.md",
            "body": "# Ethereum Source",
            "frontmatter": {"project": "crypto"},
        },
        [
            {
                "path": "Indexes/Ethereum Month Index.md",
                "relation": "contains",
            }
        ],
    )

    assert calls[0].url.path == "/obsidian/report-bundles/upsert"
    body = loads_json(calls[0].content or b"{}")
    assert body["idempotency_key"] == "ethereum:2026-08-03"
    assert body["source"]["frontmatter"] == {"project": "crypto"}
    assert body["graph_owners"] == [
        {"path": "Indexes/Ethereum Month Index.md", "relation": "contains"}
    ]
    assert body["verify"] == {
        "index_status": True,
        "incoming_edges": True,
        "duplicates": True,
    }


def test_mcp_exact_path_and_canonical_identity_map_without_fuzzy_search() -> None:
    """Identity MCP tools should use focused exact-path and resolver endpoints."""
    client, calls = _client()

    async def run_tools() -> None:
        await ObsidianNoteReadGateway.check_path_exists(
            client, "Contexts/Projects/Source.md"
        )
        await ObsidianNoteReadGateway.resolve_canonical_identity(
            client,
            "Crypto Intelligence Trader",
            "XRP Morning Read",
            "2026-08-03",
            "XRP",
        )

    anyio.run(run_tools)

    assert [request.method for request in calls] == ["GET", "POST"]
    assert calls[0].url.path == "/obsidian/notes/check-path"
    assert calls[0].url.params["path"] == "Contexts/Projects/Source.md"
    assert calls[1].url.path == "/obsidian/notes/resolve-canonical-identity"
    assert loads_json(calls[1].content or b"{}") == {
        "project": "Crypto Intelligence Trader",
        "report": "XRP Morning Read",
        "date": "2026-08-03",
        "entity": "XRP",
    }


def test_mcp_memory_steward_readiness_delegates_to_single_backend_endpoint() -> None:
    """Readiness MCP gateway should issue one GET /operations/memory-steward/readiness call."""
    client, calls = _client_with_payload(
        {
            "ready": True,
            "status": "ready",
            "project": "heterarchy-alexandria",
            "rag": {"fts": "HEALTHY", "vector": "HEALTHY", "embedding": "HEALTHY"},
            "warnings": [],
            "next_actions": [],
        }
    )

    payload = _run_json(
        alexandria_memory_steward_readiness(
            client, project="heterarchy-alexandria", max_compact_age_days=45
        )
    )

    assert len(calls) == 1
    assert calls[0].method == "GET"
    assert str(calls[0].url) == (
        "http://backend:8000/operations/memory-steward/readiness"
        "?max_compact_age_days=45&project=heterarchy-alexandria"
    )
    assert payload["ready"] is True
    assert payload["status"] == "ready"


def test_mcp_memory_steward_refresh_delegates_to_single_backend_endpoint() -> None:
    """Refresh MCP gateway should issue one POST /operations/memory-steward/refresh-current-compact call."""
    client, calls = _client_with_payload(
        {
            "status": "draft_created",
            "apply": True,
            "force": False,
            "refresh_required": True,
            "blocked_reasons": [],
            "blocked_next_actions": [],
            "created": {"id": "compact-repair-draft", "status": "DRAFT"},
        }
    )

    payload = _run_json(
        alexandria_memory_steward_refresh_current_compact(
            client,
            project="heterarchy-alexandria",
            max_compact_age_days=30,
            apply=True,
            draft_only=True,
            covered_to="2026-07-15T00:00:00Z",
        )
    )

    assert len(calls) == 1
    assert calls[0].method == "POST"
    assert calls[0].url.path == "/operations/memory-steward/refresh-current-compact"
    request_body = loads_json(calls[0].content or b"{}")
    assert request_body == {
        "project": "heterarchy-alexandria",
        "max_compact_age_days": 30,
        "apply": True,
        "force": False,
        "covered_to": "2026-07-15T00:00:00Z",
        "draft_only": True,
    }
    assert payload["status"] == "draft_created"
    assert payload["created"]["id"] == "compact-repair-draft"


def test_mcp_vault_operation_tools_map_to_safe_vault_endpoints() -> None:
    """Manual vault operation tools should call typed safe endpoints."""
    client, calls = _client()
    moves = [
        {
            "source_path": "Alexandria/_Inbox/Captures/Loose.md",
            "destination_path": "Alexandria/Contexts/Projects/Loose.md",
            "reason": "classify captured context",
        }
    ]

    async def run_tools() -> None:
        await alexandria_vault_inventory(client, scope_path="Alexandria/_Inbox")
        await alexandria_vault_path_search(
            client, query="Loose", scope_path="Alexandria/_Inbox"
        )
        await alexandria_vault_move_plan(client, moves=moves)
        await alexandria_vault_apply_moves(
            client,
            moves=moves,
            report_path="Alexandria/_Ops/Vault/Reports/manual-apply",
            verification_query="Loose",
        )

    anyio.run(run_tools)

    methods_and_paths = [
        (request.method, str(request.url).removeprefix("http://backend:8000"))
        for request in calls
    ]
    inventory_body = loads_json(calls[0].content or b"{}")
    path_search_body = loads_json(calls[1].content or b"{}")
    move_plan_body = loads_json(calls[2].content or b"{}")
    apply_body = loads_json(calls[3].content or b"{}")

    assert methods_and_paths == [
        ("POST", "/obsidian/vault/inventory"),
        ("POST", "/obsidian/vault/path-search"),
        ("POST", "/obsidian/vault/move-plan"),
        ("POST", "/obsidian/vault/apply-moves"),
    ]
    assert inventory_body == {"scope_path": "Alexandria/_Inbox"}
    assert path_search_body == {
        "query": "Loose",
        "scope_path": "Alexandria/_Inbox",
    }
    assert move_plan_body == {"moves": moves}
    assert apply_body == {
        "moves": moves,
        "reindex": True,
        "report_path": "Alexandria/_Ops/Vault/Reports/manual-apply",
        "verification_query": "Loose",
    }


def test_mcp_context_supersede_tool_maps_to_canonical_endpoint() -> None:
    """Context supersede MCP tool should preserve source-qualified IDs."""
    client, calls = _client()

    _run_json(
        alexandria_supersede_context(
            client,
            "obsidian:old/1",
            "obsidian:new/1",
        )
    )

    assert calls[0].method == "POST"
    assert str(calls[0].url) == (
        "http://backend:8000/memory/contexts/obsidian%3Aold%2F1/supersede"
    )
    assert loads_json(calls[0].content or b"{}") == {
        "replacement_context_id": "obsidian:new/1"
    }


def test_fastapi_app_accepts_tunnel_host_for_streamable_http_mcp() -> None:
    """FastAPI should expose MCP to reverse-tunnel hosts without 421."""
    app = create_app(application_container(mcp_auth_mode="none"))
    initialize_request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1.0"},
        },
    }

    try:
        with TestClient(
            app, base_url="https://b973-121-135-181-35.ngrok-free.app"
        ) as client:
            response = client.post(
                "/mcp/",
                json=initialize_request,
                headers={"Accept": "application/json, text/event-stream"},
            )
    finally:
        default_app.state.container.wire(packages=_ROUTER_PACKAGES)

    assert response.status_code == 200
    assert response.json()["result"]["serverInfo"]["name"] == "heterarchy-alexandria"


def test_mcp_v2_transport_security_allows_tunnel_host() -> None:
    """Non-local binds should explicitly disable localhost-only protection."""
    tunnel_security = mcp_transport_security(DEFAULT_MCP_TRANSPORT_HOST)

    assert tunnel_security is not None
    assert tunnel_security.enable_dns_rebinding_protection is False
    assert mcp_transport_security("localhost") is None


def test_fastmcp_server_registers_required_alexandria_tools() -> None:
    """MCP exposes the exact 26 consolidated agent composites and operational tools."""
    client, _ = _client()
    server = build_mcp_server(client=client)

    tools = anyio.run(server.list_tools)
    names = {tool.name for tool in tools}

    composite_names = {
        "alexandria_recall",
        "alexandria_verified_upsert",
        "alexandria_verify",
        "alexandria_relate",
        "alexandria_execute_managed_spec",
    }
    for tool in tools:
        if tool.name in composite_names:
            assert tool.output_schema is not None
    assert names == {
        "alexandria_recall",
        "alexandria_context_brief",
        "alexandria_rag_status",
        "alexandria_verified_upsert",
        "alexandria_verify",
        "alexandria_get_mutation_outcome",
        "alexandria_relate",
        "alexandria_execute_managed_spec",
        "alexandria_read_note",
        "alexandria_create_note",
        "alexandria_update_note",
        "alexandria_repair_note",
        "alexandria_graph_care",
        "alexandria_temporal_coverage",
        "alexandria_vault_move_plan",
        "alexandria_get_memory_compact",
        "alexandria_edit_memory_compact_draft",
        "alexandria_review_memory_compact_draft",
        "alexandria_apply_reviewed_memory_compact",
        "alexandria_memory_steward_readiness",
        "alexandria_memory_steward_refresh_current_compact",
        "alexandria_operational_readiness",
        "alexandria_recover",
        "alexandria_skill_contract_status",
        "alexandria_reindex_context_embeddings",
        "alexandria_maintenance_queue",
    }
    assert {
        "alexandria_complete_skill_acquisition",
        "alexandria_ask_librarian",
        "alexandria_create_memory_resume_package",
        "alexandria_get_memory_resume_package",
        "alexandria_preview_memory_reconciliation",
        "alexandria_get_memory_reconciliation_result",
        "alexandria_mark_memory_conflict_reviewing",
        "alexandria_search",
        "alexandria_search_vault",
        "alexandria_read_note_raw",
        "alexandria_repair_note_raw",
        "alexandria_upsert_note",
        "alexandria_batch_read_notes",
        "alexandria_batch_write_notes",
        "alexandria_vault_inventory",
        "alexandria_vault_path_search",
        "alexandria_vault_apply_moves",
        "alexandria_graph_list_issues",
        "alexandria_memory_steward_diagnose",
        "alexandria_memory_steward_seal",
    }.isdisjoint(names)


def _revision_probe_tool(name: str, property_name: str) -> Tool:
    """Build one minimal discovery tool definition for revision assertions."""
    return Tool(
        name=name,
        input_schema={
            "type": "object",
            "properties": {property_name: {"type": "string"}},
            "required": [property_name],
        },
    )


def _observed_toolset_revision(tools: list[Tool]) -> str:
    """Return the single revision stamped across one tools/list response."""
    revisions = {
        tool.meta[TOOLSET_REVISION_META_KEY] if tool.meta else None for tool in tools
    }
    assert len(revisions) == 1
    revision = revisions.pop()
    assert isinstance(revision, str)
    return revision


def test_mcp_tools_list_carries_stable_toolset_revision() -> None:
    """Every tools/list entry carries one stable revision across calls."""
    client, _ = _client()
    server = build_mcp_server(client=client)

    first = anyio.run(server.list_tools)
    second = anyio.run(server.list_tools)

    revision = _observed_toolset_revision(first)
    assert len(revision) == 16
    assert _observed_toolset_revision(second) == revision
    names = {tool.name for tool in first}
    assert {
        "alexandria_recall",
        "alexandria_verified_upsert",
    } <= names


def test_mcp_toolset_revision_changes_when_tool_is_added() -> None:
    """Adding one tool must change the revision observed on tools/list."""
    client, _ = _client()
    base_server = build_mcp_server(client=client)
    extended_server = build_mcp_server(client=client)

    @extended_server.tool(name="alexandria_test_revision_probe")
    async def _revision_probe(marker: str) -> JSONValue:
        return marker

    base_revision = _observed_toolset_revision(anyio.run(base_server.list_tools))
    extended_revision = _observed_toolset_revision(
        anyio.run(extended_server.list_tools)
    )

    assert base_revision != extended_revision


def test_mcp_toolset_revision_changes_when_tool_schema_changes() -> None:
    """A same-named tool with a different input schema must move the revision."""
    client, _ = _client()
    first_server = build_mcp_server(client=client)
    second_server = build_mcp_server(client=client)

    @first_server.tool(name="alexandria_test_schema_probe")
    async def _schema_probe_compact(marker: str) -> JSONValue:
        return marker

    @second_server.tool(name="alexandria_test_schema_probe")
    async def _schema_probe_extended(marker: str, extra: int) -> JSONValue:
        return marker

    first_revision = _observed_toolset_revision(anyio.run(first_server.list_tools))
    second_revision = _observed_toolset_revision(anyio.run(second_server.list_tools))

    assert first_revision != second_revision


def test_mcp_toolset_revision_ignores_registration_order() -> None:
    """Registering the same additions in a different order keeps one revision."""
    client, _ = _client()
    first_server = build_mcp_server(client=client)
    second_server = build_mcp_server(client=client)

    @first_server.tool(name="alexandria_test_order_probe_a")
    async def _order_probe_a(marker: str) -> JSONValue:
        return marker

    @first_server.tool(name="alexandria_test_order_probe_b")
    async def _order_probe_b(marker: str) -> JSONValue:
        return marker

    @second_server.tool(name="alexandria_test_order_probe_b")
    async def _order_probe_b(marker: str) -> JSONValue:
        return marker

    @second_server.tool(name="alexandria_test_order_probe_a")
    async def _order_probe_a(marker: str) -> JSONValue:
        return marker

    first_revision = _observed_toolset_revision(anyio.run(first_server.list_tools))
    second_revision = _observed_toolset_revision(anyio.run(second_server.list_tools))

    assert first_revision == second_revision


def test_mcp_toolset_revision_normalizes_schema_key_order() -> None:
    """Dict key order inside an input schema cannot wiggle the revision."""
    first = [
        _revision_probe_tool("alexandria_b_tool", "alpha"),
        _revision_probe_tool("alexandria_a_tool", "beta"),
    ]
    second = [
        _revision_probe_tool("alexandria_a_tool", "beta"),
        Tool(
            name="alexandria_b_tool",
            input_schema={
                "required": ["alpha"],
                "properties": {"alpha": {"type": "string"}},
                "type": "object",
            },
        ),
    ]

    assert compute_toolset_revision(second) == compute_toolset_revision(first)
