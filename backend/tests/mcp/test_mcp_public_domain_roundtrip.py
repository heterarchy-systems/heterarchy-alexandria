"""Real public MCP JSON to FastAPI/domain roundtrip evidence for WP15."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import anyio
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.cli.gateways.compact_http_gateway import (
    CompactDraftHttpGateway,
    CompactHttpGateway,
)
from app.cli.gateways.ops_http_gateway import OpsMaintenanceHttpGateway
from app.main import app
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.server_runtime import build_mcp_server
from app.mcp_server.tools.mcp_backend_gateway import HttpMcpBackendGateway
from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig
from app.memory.domain.event_enum.context_enums import ContextKind
from app.platform.composition.in_process_mcp_backend_gateway import (
    InProcessMcpBackendGateway,
)
from app.platform.lifecycle.provider_resolution import resolve_provider
from app.shared.infrastructure.database import Database


@asynccontextmanager
async def _database_session() -> AsyncIterator[AsyncSession]:
    """Open one real PostgreSQL session inside the active test loop."""
    database = Database(database_url=os.environ["DATABASE_URL"])
    try:
        async with database.session() as session:
            yield session
    finally:
        await database.shutdown()


def _client() -> AlexandriaApiClient:
    """Build the native MCP HTTP client over the real FastAPI app."""
    return AlexandriaApiClient(
        McpApiConfig(base_url="http://localhost", timeout=30.0),
        transport=httpx.ASGITransport(app=app),
    )


async def _run_tool(server: Any, name: str, arguments: dict[str, Any]) -> Any:
    """Run one registered MCP tool with raw JSON arguments."""
    tool = server._tool_manager.get_tool(name)
    assert tool is not None, name
    return await tool.run(dict(arguments), None, convert_result=True)


async def _with_lifespan(scenario: Any) -> Any:
    """Run one roundtrip while owning the production app resource lifespan."""
    async with app.router.lifespan_context(app):
        return await scenario()


def _payload(result: Any) -> dict[str, Any]:
    """Extract the declared JSON object from one successful MCP result."""
    assert not result.is_error, result.content
    structured = result.structured_content
    assert isinstance(structured, dict)
    nested = structured.get("result")
    return nested if isinstance(nested, dict) else structured


def _server() -> Any:
    """Compose registered production tools against the real local API app."""
    return build_mcp_server(
        gateway=HttpMcpBackendGateway(_client()), local_oauth_runtime=None
    )


def _upsert_request(
    *,
    key: str,
    body: str,
    expected_content_hash: str | None = None,
) -> dict[str, Any]:
    """Build one public JSON verified-upsert request."""
    request: dict[str, Any] = {
        "identity": {
            "project": "wp15-public-roundtrip",
            "report": "public-boundary",
            "date": "2026-09-30",
            "entity": "mcp",
        },
        "title": "WP15 public boundary",
        "body": body,
        "alexandria_type": "context",
        "idempotency_key": key,
    }
    if expected_content_hash is not None:
        request["expected_content_hash"] = expected_content_hash
    return {"request": request}


def test_registered_verified_upsert_roundtrips_create_replay_update_cas_and_readback() -> (
    None
):
    """Registered MCP JSON reaches the real write, replay, CAS, and durable readback paths."""

    async def scenario() -> None:
        server = _server()
        first = _payload(
            await _run_tool(
                server,
                "alexandria_verified_upsert",
                _upsert_request(key="wp15:create", body="# First body"),
            )
        )
        replay = _payload(
            await _run_tool(
                server,
                "alexandria_verified_upsert",
                _upsert_request(key="wp15:create", body="# First body"),
            )
        )
        assert first["operation"] == "created"
        assert replay["operation"] == "idempotent_replay"
        assert replay["content_hash"] == first["content_hash"]

        updated = _payload(
            await _run_tool(
                server,
                "alexandria_verified_upsert",
                _upsert_request(
                    key="wp15:update",
                    body="# Updated body",
                    expected_content_hash=first["content_hash"],
                ),
            )
        )
        assert updated["operation"] == "updated"
        assert updated["content_hash"] != first["content_hash"]

        with pytest.raises(Exception, match="HTTP 409"):
            await _run_tool(
                server,
                "alexandria_verified_upsert",
                _upsert_request(
                    key="wp15:stale",
                    body="# Stale update",
                    expected_content_hash=first["content_hash"],
                ),
            )

        readback = _payload(
            await _run_tool(
                server,
                "alexandria_read_note",
                {"path": updated["canonical_path"]},
            )
        )
        assert readback["content_hash"] == updated["content_hash"]
        assert readback["path"] == updated["canonical_path"]

    anyio.run(_with_lifespan, scenario)


async def _seed_recall_context() -> None:
    """Seed one real canonical Context with FTS evidence."""
    async with _database_session() as session:
        await seed_obsidian_context(
            session,
            os.environ["SERVICE_OBSIDIAN_VAULT_PATH"],
            alexandria_root=os.environ["SERVICE_ALEXANDRIA_OBSIDIAN_ROOT"],
            note_id=f"wp15_recall_source_{uuid4().hex}",
            title="WP15 recall source",
            body="# WP15 recall\n\nPublic boundary FTS evidence.",
            project="wp15-recall",
            kind=ContextKind.HANDOFF,
        )


def test_registered_recall_exposes_strict_scope_nullable_provenance_and_trace() -> None:
    """Recall JSON traverses the real route and keeps unavailable lanes explicit."""

    async def scenario() -> None:
        await _seed_recall_context()
        server = _server()
        auto = _payload(
            await _run_tool(
                server,
                "alexandria_recall",
                {
                    "request": {
                        "query": "Public boundary FTS evidence",
                        "project": "wp15-recall",
                    }
                },
            )
        )
        strict = _payload(
            await _run_tool(
                server,
                "alexandria_recall",
                {
                    "request": {
                        "query": "Public boundary FTS evidence",
                        "scope_mode": "STRICT",
                        "include_scopes": ["PROJECT"],
                        "project": "wp15-recall",
                    }
                },
            )
        )
        assert auto["matches"]
        assert strict["recall_scopes"] == ["PROJECT"]
        provenance = auto["matches"][0]["provenance"]
        assert provenance.get("vector_score") is None
        assert provenance.get("graph_score") is None
        assert "trace" in auto
        assert isinstance(auto["trace"]["stages"], list)
        assert all(
            {"route", "status", "warnings", "degraded"} <= set(stage)
            for stage in auto["trace"]["stages"]
        )

    anyio.run(_with_lifespan, scenario)


async def _seed_brief_context(note_id: str, body: str) -> None:
    """Seed or update the real canonical Context behind the registered brief tool."""
    async with _database_session() as session:
        await seed_obsidian_context(
            session,
            os.environ["SERVICE_OBSIDIAN_VAULT_PATH"],
            alexandria_root=os.environ["SERVICE_ALEXANDRIA_OBSIDIAN_ROOT"],
            note_id=note_id,
            title="WP15 brief source",
            body=body,
            project="wp15-brief",
            kind=ContextKind.HANDOFF,
        )


def test_registered_context_brief_suppresses_and_refetches_real_source() -> None:
    """The registered brief tool preserves source hashes for suppression/refetch."""

    async def scenario() -> None:
        note_id = f"wp15_brief_source_{uuid4().hex}"
        await _seed_brief_context(
            note_id, "# WP15 brief\n\nBrief source retrieval evidence."
        )
        server = _server()
        request = {
            "query": "Brief source retrieval evidence",
            "project": "wp15-brief",
            "include_scopes": ["PROJECT"],
        }
        first = _payload(await _run_tool(server, "alexandria_context_brief", request))
        assert first["entries"]
        delivered = [
            [entry["context_id"], entry["content_hash"]] for entry in first["entries"]
        ]
        suppressed = _payload(
            await _run_tool(
                server,
                "alexandria_context_brief",
                {**request, "previously_delivered": delivered},
            )
        )
        assert suppressed["entries"] == []
        assert suppressed["already_delivered"]

        await _seed_brief_context(
            note_id, "# WP15 brief\n\nUpdated source content for refetch."
        )
        refetched = _payload(
            await _run_tool(
                server,
                "alexandria_context_brief",
                {
                    **request,
                    "previously_delivered": [[delivered[0][0], "stale-hash"]],
                },
            )
        )
        assert refetched["entries"]
        assert refetched["entries"][0]["delivery_status"] == "changed"

    anyio.run(_with_lifespan, scenario)


def test_registered_draft_edit_review_apply_binds_final_body_and_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real source/body journey; only independent RAG health admission is controlled."""
    from tests.memory.interface.test_memory_compact_router import _FakeContextService
    from tests.memory.test_memory_compact_service import _compact_body

    from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
        ContextEmbeddingMaintenanceService,
    )
    from app.memory.domain.event_enum.context_enums import RagHealthState

    async def admitted_rag_health(_service):
        return await _FakeContextService(
            RagHealthState.HEALTHY
        ).rag_health_with_index_status()

    async def denied_rag_health(_service):
        return await _FakeContextService(
            RagHealthState.DEGRADED
        ).rag_health_with_index_status()

    async def scenario() -> None:
        server = _server()
        source_request = _upsert_request(
            key="wp15:draft-source", body="# Project decision evidence"
        )
        source_request["request"]["identity"]["entity"] = "draft-source"
        source = _payload(
            await _run_tool(server, "alexandria_verified_upsert", source_request)
        )
        covered_at = datetime(2026, 5, 10, tzinfo=UTC)
        body = _compact_body(
            covered_from=covered_at,
            covered_to=covered_at,
            project="wp15-public-roundtrip",
        ).replace("Context source supports", "Project decision evidence supports")
        monkeypatch.setattr(
            ContextEmbeddingMaintenanceService,
            "rag_health_with_index_status",
            admitted_rag_health,
        )
        compact_gateway = CompactHttpGateway(_client())
        draft_gateway = CompactDraftHttpGateway(_client())
        refreshed = await compact_gateway.refresh_current(
            project="wp15-public-roundtrip",
            max_compact_age_days=30,
            apply=True,
            force=False,
            draft_only=True,
            covered_to="2026-05-10T00:00:00Z",
            source_refs=[
                {
                    "source_type": "obsidian",
                    "source_id": source["note_id"],
                    "title": "Project decision evidence",
                    "detail_path": source["canonical_path"],
                    "source_hash": source["content_hash"],
                }
            ],
            final_markdown=body,
            semantic_template=None,
        )
        assert isinstance(refreshed, dict)
        assert refreshed["status"] == "draft_created", refreshed
        draft = refreshed["created"]
        assert isinstance(draft, dict)
        old_review = await draft_gateway.review_draft(compact_id=draft["id"])
        assert isinstance(old_review, dict)
        edited = await draft_gateway.edit_draft(
            compact_id=draft["id"],
            expected_draft_hash=draft["draft_hash"],
            markdown_body=body + "\nProject-specific final decision.\n",
        )
        assert isinstance(edited, dict)
        assert edited["review_receipt_hash"] is None
        monkeypatch.setattr(
            ContextEmbeddingMaintenanceService,
            "rag_health_with_index_status",
            denied_rag_health,
        )
        with pytest.raises(Exception, match="400"):
            await draft_gateway.apply_reviewed(
                compact_id=draft["id"],
                expected_review_hash=str(old_review["review_hash"]),
            )
        monkeypatch.setattr(
            ContextEmbeddingMaintenanceService,
            "rag_health_with_index_status",
            admitted_rag_health,
        )
        with pytest.raises(Exception, match="409"):
            await draft_gateway.apply_reviewed(
                compact_id=draft["id"],
                expected_review_hash=str(old_review["review_hash"]),
            )
        review = await draft_gateway.review_draft(compact_id=draft["id"])
        assert isinstance(review, dict)
        assert review["total_score"] == review["max_score"] == 20
        applied = await draft_gateway.apply_reviewed(
            compact_id=draft["id"],
            expected_review_hash=str(review["review_hash"]),
        )
        assert isinstance(applied, dict)
        assert applied["reviewed_body_hash"] == applied["current_body_hash"]
        assert applied["review_receipt_hash"] == review["review_hash"]
        assert applied["review_attestation_status"] == "VERIFIED"
        current = await compact_gateway.get_compact(
            project="wp15-public-roundtrip",
            compact_id=None,
            list_artifacts=False,
            status=None,
            limit=20,
            offset=0,
        )
        assert isinstance(current, dict)
        assert current["id"] == draft["id"]
        assert "Project-specific final decision." in str(current["markdown_body"])
        assert "current_memory_compact_stale" not in current["warnings"]
        from sqlalchemy.exc import SQLAlchemyError

        from app.obsidian.infrastructure.repositories.reading.obsidian_index_note_store import (
            ObsidianIndexNoteStore,
        )

        async def unavailable(*_args, **_kwargs):
            raise SQLAlchemyError("batch read unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(ObsidianIndexNoteStore, "get_by_ids", unavailable)
            unavailable_review = await compact_gateway.readiness(
                project="wp15-public-roundtrip", max_compact_age_days=30
            )
            assert (
                "source_unavailable"
                in unavailable_review["current_memory_compact_review"]["stale_reasons"]
            )
            assert source["note_id"] not in str(unavailable_review)

        # The next CURRENT can cite the previous revision after it is superseded.
        follow_up = await compact_gateway.refresh_current(
            project="wp15-public-roundtrip",
            max_compact_age_days=30,
            apply=True,
            force=True,
            draft_only=False,
            covered_to=applied["updated_at"],
            source_refs=[
                {
                    "source_type": "memory_compact",
                    "source_id": draft["id"],
                    "title": "Project decision evidence",
                    "detail_path": f"/memory/compacts/{draft['id']}",
                    "source_hash": applied["current_body_hash"],
                }
            ],
            final_markdown=body,
            semantic_template=None,
        )
        assert follow_up["post_refresh_readiness"]["ready"] is True
        successor = follow_up["created"]["id"]
        later = _upsert_request(
            key="wp15:uncovered", body="# A later, independent decision"
        )
        later["request"]["identity"].update(report="policy", entity="new-rule")
        later["request"]["context_kind"] = "DECISION"
        _payload(await _run_tool(server, "alexandria_verified_upsert", later))
        stale = await compact_gateway.get_compact(
            project="wp15-public-roundtrip",
            compact_id=None,
            list_artifacts=False,
            status=None,
            limit=20,
            offset=0,
        )
        assert stale["id"] == successor
        assert "current_memory_compact_stale" in stale["warnings"]

        # The successor cannot re-publish its predecessor's withdrawn source.
        (
            Path(os.environ["SERVICE_OBSIDIAN_VAULT_PATH"]) / source["canonical_path"]
        ).unlink()
        blocked = await compact_gateway.readiness(
            project="wp15-public-roundtrip", max_compact_age_days=30
        )
        assert (
            "source_unavailable"
            in blocked["current_memory_compact_review"]["stale_reasons"]
        )
        assert draft["id"] not in str(blocked)
        with pytest.raises(Exception, match="400"):
            await compact_gateway.get_compact(
                project="wp15-public-roundtrip",
                compact_id=None,
                list_artifacts=False,
                status=None,
                limit=20,
                offset=0,
            )

    anyio.run(_with_lifespan, scenario)


def test_registered_direct_vault_recovery_rebuilds_index_and_graph() -> None:
    """Direct CLI recovery triggers Vault index and graph projection rebuilds end to end."""

    async def scenario():
        server = _server()
        source_request = _upsert_request(
            key="wp15:recovery-source", body="# Recovery representative source"
        )
        source_request["request"]["identity"]["entity"] = "recovery-source"
        source_request["request"]["title"] = "Recovery representative source"
        source = _payload(
            await _run_tool(server, "alexandria_verified_upsert", source_request)
        )
        assert source["canonical_path"]
        ops_gateway = OpsMaintenanceHttpGateway(_client())
        rebuilt = await ops_gateway.recover()
        assert isinstance(rebuilt, dict)
        assert int(rebuilt["files_indexed"]) >= 1
        graph = rebuilt.get("graph_projection")
        assert isinstance(graph, dict)
        assert graph["status"] == "completed"

    anyio.run(_with_lifespan, scenario)


def test_project_read_endpoint_applies_the_server_grant_to_every_mcp_surface() -> None:
    async def scenario() -> None:
        owner = _server()
        suffix = uuid4().hex
        own = _upsert_request(
            key=f"scope:own:{suffix}", body="shared boundary phrase here"
        )
        own["request"]["identity"]["entity"] = suffix
        own["request"]["available_at"] = "2026-09-30T00:00:00Z"
        foreign = _upsert_request(
            key=f"scope:other:{suffix}", body="shared boundary phrase PRIVATE"
        )
        foreign["request"]["identity"]["project"] = "foreign"
        foreign["request"]["identity"]["entity"] = suffix
        a = _payload(await _run_tool(owner, "alexandria_verified_upsert", own))
        b = _payload(await _run_tool(owner, "alexandria_verified_upsert", foreign))
        project = own["request"]["identity"]["project"]
        server = build_mcp_server(
            gateway=InProcessMcpBackendGateway(
                container=app.state.container,
                database=await resolve_provider(app.state.container.database),
                read_project=project,
            ),
            local_oauth_runtime=None,
        )
        common = {
            "project": project,
            "query": "shared boundary phrase",
            "strategy": "FTS_ONLY",
        }
        brief = _payload(await _run_tool(server, "alexandria_context_brief", common))
        assert [e["context_id"] for e in brief["entries"]] == [
            "obsidian:" + a["note_id"]
        ]
        parsed = _payload(
            await _run_tool(server, "alexandria_read_note", {"note_id": a["note_id"]})
        )
        assert parsed["id"] == a["note_id"]
        missed = _payload(
            await _run_tool(
                server,
                "alexandria_recall",
                {
                    "request": {
                        **common,
                        "exact_selector": {"note_id": b["note_id"]},
                        "exact_only": True,
                    }
                },
            )
        )
        assert missed["matches"] == []
        assert missed["trace"]["search_call_count"] == 0
        assert "PRIVATE" not in str(missed)
        for name, args in (
            ("alexandria_read_note", {"note_id": b["note_id"]}),
            ("alexandria_read_note", {"path": b["canonical_path"]}),
            ("alexandria_read_note", {"note_id": a["note_id"], "raw": True}),
            ("alexandria_context_brief", {**common, "project": "foreign"}),
            (
                "alexandria_recall",
                {"request": {**common, "related_projects": ["foreign"]}},
            ),
            ("alexandria_verified_upsert", own),
            (
                "alexandria_relate",
                {
                    "request": {
                        "source_note_id": a["note_id"],
                        "target_note_id": b["note_id"],
                        "relation": "related",
                        "idempotency_key": "blocked",
                    }
                },
            ),
        ):
            with pytest.raises(Exception, match=r"HTTP (403|404)") as err:
                await _run_tool(server, name, args)
            assert b["note_id"] not in str(err.value)
            assert b["canonical_path"] not in str(err.value)

        cutoff = datetime.now(UTC).isoformat()
        history = {"request": {**common, "as_of": cutoff, "known_at": cutoff}}
        witnessed = _payload(await _run_tool(owner, "alexandria_recall", history))
        assert len(witnessed["matches"]) == 1

        # A moved/deleted source must not survive in briefs, even with matching indexed metadata.
        removed = Path(os.environ["SERVICE_OBSIDIAN_VAULT_PATH"]) / a["canonical_path"]
        removed.unlink()
        unverified = _payload(await _run_tool(owner, "alexandria_recall", history))
        assert unverified["matches"] == []
        assert unverified["warnings"]
        with pytest.raises(Exception, match="HTTP 404"):
            await _run_tool(server, "alexandria_context_brief", common)

    anyio.run(_with_lifespan, scenario)


def test_in_process_mcp_gateway_roundtrips_core_tools_with_http_error_parity() -> None:
    """InProcessMcpBackendGateway executes Core-5 tools directly with identical error mapping."""

    async def scenario() -> None:
        database = await resolve_provider(app.state.container.database)
        server = build_mcp_server(
            gateway=InProcessMcpBackendGateway(
                container=app.state.container,
                database=database,
                read_project=None,
            ),
            local_oauth_runtime=None,
        )
        suffix = uuid4().hex[:8]
        first_req = _upsert_request(
            key=f"wp15:inproc-a:{suffix}", body="# In-process node A"
        )
        first_req["request"]["identity"]["entity"] = f"mcp-a-{suffix}"
        first = _payload(
            await _run_tool(
                server,
                "alexandria_verified_upsert",
                first_req,
            )
        )
        second_req = _upsert_request(
            key=f"wp15:inproc-b:{suffix}", body="# In-process node B"
        )
        second_req["request"]["identity"]["entity"] = f"mcp-b-{suffix}"
        second = _payload(
            await _run_tool(
                server,
                "alexandria_verified_upsert",
                second_req,
            )
        )
        assert first["operation"] == "created"
        assert second["operation"] == "created"

        stale_req = _upsert_request(
            key=f"wp15:inproc-stale:{suffix}",
            body="# Stale",
            expected_content_hash="0" * 64,
        )
        stale_req["request"]["identity"]["entity"] = f"mcp-a-{suffix}"
        with pytest.raises(Exception, match="HTTP 409"):
            await _run_tool(
                server,
                "alexandria_verified_upsert",
                stale_req,
            )

        parsed = _payload(
            await _run_tool(
                server,
                "alexandria_read_note",
                {"path": first["canonical_path"]},
            )
        )
        raw_read = _payload(
            await _run_tool(
                server,
                "alexandria_read_note",
                {"note_id": first["note_id"], "raw": True},
            )
        )
        assert parsed["id"] == first["note_id"]
        assert raw_read["parse_status"] == "OK"

        related = _payload(
            await _run_tool(
                server,
                "alexandria_relate",
                {
                    "request": {
                        "source_note_id": first["note_id"],
                        "target_note_id": second["note_id"],
                        "relation": "related",
                        "idempotency_key": "wp15:inproc-rel",
                    }
                },
            )
        )
        assert related["source_note_id"] == first["note_id"]

        brief = _payload(
            await _run_tool(
                server,
                "alexandria_context_brief",
                {
                    "query": "In-process node A",
                    "project": "wp15-public-roundtrip",
                },
            )
        )
        assert "entries" in brief

        recalled = _payload(
            await _run_tool(
                server,
                "alexandria_recall",
                {
                    "request": {
                        "query": "In-process node A",
                        "project": "wp15-public-roundtrip",
                    }
                },
            )
        )
        assert "matches" in recalled

    anyio.run(_with_lifespan, scenario)
