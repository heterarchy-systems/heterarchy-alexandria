"""HTTP contract parity tests for compact, notes, graph, and ops CLI workflows."""

from __future__ import annotations

import io
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app import cli
from app.cli import maintenance_command_context
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig
from app.shared.serialization.orjson_codec import dumps_json, loads_json


class RecordedRequest:
    """Capture one outbound HTTP request dispatched by the CLI."""

    def __init__(self, request: httpx.Request) -> None:
        self.method = request.method
        self.path = request.url.raw_path.split(b"?", 1)[0].decode("ascii")
        self.params = dict(request.url.params.multi_items())
        self.body = loads_json(request.content) if request.content else None


def _install_mock_backend(
    monkeypatch: pytest.MonkeyPatch,
    responder: Callable[[RecordedRequest], tuple[int, object]],
) -> list[RecordedRequest]:
    """Redirect CLI API calls through an in-memory httpx.MockTransport."""
    recorded: list[RecordedRequest] = []

    def handler(request: httpx.Request) -> httpx.Response:
        entry = RecordedRequest(request)
        recorded.append(entry)
        status_code, payload = responder(entry)
        return httpx.Response(
            status_code=status_code,
            content=dumps_json(payload),
            headers={"content-type": "application/json"},
        )

    transport = httpx.MockTransport(handler)
    settings = McpApiConfig(base_url="http://test-backend", timeout=5.0)
    monkeypatch.setattr(
        maintenance_command_context,
        "build_api_client",
        lambda: AlexandriaApiClient(settings, transport=transport),
    )
    return recorded


def test_cli_command_closes_its_http_client_after_a_backend_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Each command owns one client and must not leave its connections open."""
    closed: list[bool] = []

    class RecordingTransport(httpx.MockTransport):
        async def aclose(self) -> None:
            closed.append(True)

    transport = RecordingTransport(lambda request: httpx.Response(503))
    monkeypatch.setattr(
        maintenance_command_context,
        "build_api_client",
        lambda: AlexandriaApiClient(
            McpApiConfig(base_url="http://test-backend", timeout=5.0),
            transport=transport,
        ),
    )

    assert cli.main(["ops", "readiness"]) == 1
    capsys.readouterr()
    assert closed == [True]


def test_compact_cli_workflows_cover_readiness_refresh_get_and_draft_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Compact subcommands should map every workflow to exact backend endpoints and file/stdin inputs."""
    recorded = _install_mock_backend(
        monkeypatch,
        lambda req: (200, {"ok": True, "path": req.path, "method": req.method}),
    )

    assert (
        cli.main(
            [
                "compact",
                "readiness",
                "--project",
                "proj-a",
                "--max-compact-age-days",
                "14",
            ]
        )
        == 0
    )
    capsys.readouterr()

    refs_file = tmp_path / "refs.json"
    refs_file.write_text(
        '[{"source_type": "note", "source_id": "n-1", "title": "T", "detail_path": "a.md"}]',
        encoding="utf-8",
    )
    template_file = tmp_path / "template.json"
    template_file.write_text('{"decisions": "Keep CLI thin"}', encoding="utf-8")
    markdown_file = tmp_path / "final.md"
    markdown_file.write_text("# Final Compact\nBody\n", encoding="utf-8")
    assert (
        cli.main(
            [
                "compact",
                "refresh",
                "--project",
                "proj-a",
                "--apply",
                "--draft-only",
                "--covered-to",
                "2026-09-08T00:00:00Z",
                "--source-refs-json",
                f"@{refs_file}",
                "--semantic-template-file",
                str(template_file),
                "--body-file",
                str(markdown_file),
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli.main(["compact", "get", "--project", "proj-a"]) == 0
    capsys.readouterr()
    assert cli.main(["compact", "get", "--compact-id", "cmp/1"]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "compact",
                "get",
                "--list",
                "--project",
                "proj-a",
                "--status",
                "DRAFT",
                "--limit",
                "99",
                "--offset",
                "5",
            ]
        )
        == 0
    )
    capsys.readouterr()

    draft_file = tmp_path / "draft.md"
    draft_file.write_text("# Edited Draft\nDetails\n", encoding="utf-8")
    assert (
        cli.main(
            [
                "compact",
                "edit",
                "--compact-id",
                "cmp-1",
                "--expected-draft-hash",
                "a" * 64,
                "--body-file",
                str(draft_file),
            ]
        )
        == 0
    )
    capsys.readouterr()

    monkeypatch.setattr(sys, "stdin", io.StringIO("# Stdin Draft\n"))
    assert (
        cli.main(
            [
                "compact",
                "edit",
                "--compact-id",
                "cmp-1",
                "--expected-draft-hash",
                "b" * 64,
                "--body-file",
                "-",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli.main(["compact", "review", "--compact-id", "cmp-1"]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "compact",
                "apply",
                "--compact-id",
                "cmp-1",
                "--expected-review-hash",
                "c" * 64,
            ]
        )
        == 0
    )
    assert (
        loads_json(capsys.readouterr().out)["path"]
        == "/memory/compacts/cmp-1/mark-current"
    )

    assert [(r.method, r.path) for r in recorded] == [
        ("GET", "/operations/memory-steward/readiness"),
        ("POST", "/operations/memory-steward/refresh-current-compact"),
        ("GET", "/memory/compacts/current"),
        ("GET", "/memory/compacts/cmp%2F1"),
        ("GET", "/memory/compacts"),
        ("POST", "/memory/compacts/cmp-1/draft"),
        ("POST", "/memory/compacts/cmp-1/draft"),
        ("POST", "/memory/compacts/cmp-1/review"),
        ("POST", "/memory/compacts/cmp-1/mark-current"),
    ]
    assert recorded[0].params == {"max_compact_age_days": "14", "project": "proj-a"}
    assert recorded[1].body == {
        "max_compact_age_days": 30,
        "apply": True,
        "force": False,
        "draft_only": True,
        "project": "proj-a",
        "covered_to": "2026-09-08T00:00:00Z",
        "source_refs": [
            {
                "source_type": "note",
                "source_id": "n-1",
                "title": "T",
                "detail_path": "a.md",
            }
        ],
        "semantic_template": {"decisions": "Keep CLI thin"},
        "final_markdown": "# Final Compact\nBody\n",
    }
    assert recorded[4].params == {
        "limit": "50",
        "offset": "5",
        "project": "proj-a",
        "status": "DRAFT",
    }
    assert recorded[5].body == {
        "markdown_body": "# Edited Draft\nDetails\n",
        "expected_draft_hash": "a" * 64,
    }
    assert recorded[6].body == {
        "markdown_body": "# Stdin Draft\n",
        "expected_draft_hash": "b" * 64,
    }
    assert recorded[8].body == {"expected_review_hash": "c" * 64}


def test_notes_cli_workflows_cover_read_create_update_patch_repair_and_move(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Notes subcommands should preserve HTTP routes, strip echoed bodies, and reject bad blends."""

    def responder(req: RecordedRequest) -> tuple[int, object]:
        if (
            req.path == "/obsidian/notes/repair"
            and isinstance(req.body, dict)
            and "replacement_frontmatter" in req.body
        ):
            return 200, {
                "note_id": "note-1",
                "relative_path": "Alexandria/arch.md",
                "body_byte_exact_preserved": True,
            }
        if req.path in {
            "/obsidian/notes/create",
            "/obsidian/notes/update",
            "/obsidian/notes/repair",
        }:
            return 200, {
                "id": "note-1",
                "body": "HUGE ECHOED BODY",
                "content_hash": "h1",
            }
        return 200, {"ok": True, "path": req.path}

    recorded = _install_mock_backend(monkeypatch, responder)

    assert cli.main(["notes", "read", "--path", "Alexandria/test.md"]) == 0
    capsys.readouterr()
    assert cli.main(["notes", "read", "--note-id", "note/1"]) == 0
    capsys.readouterr()
    assert cli.main(["notes", "read", "--path", "Alexandria/test.md", "--raw"]) == 0
    capsys.readouterr()

    body_file = tmp_path / "note.md"
    body_file.write_text("# Note Body\nContent\n", encoding="utf-8")
    fm_file = tmp_path / "fm.json"
    fm_file.write_text('{"owner": "steward"}', encoding="utf-8")
    assert (
        cli.main(
            [
                "notes",
                "create",
                "--title",
                "Architecture Note",
                "--alexandria-type",
                "context",
                "--match-by",
                "path",
                "--path",
                "Alexandria/arch.md",
                "--body-file",
                str(body_file),
                "--tag",
                "cli",
                "--tag",
                "stage2",
                "--frontmatter-file",
                str(fm_file),
            ]
        )
        == 0
    )
    create_out = loads_json(capsys.readouterr().out)
    assert isinstance(create_out, dict)
    assert "body" not in create_out
    assert create_out["body_omitted"] is True

    patch_hash = "d" * 64
    assert (
        cli.main(
            [
                "notes",
                "update",
                "--path",
                "Alexandria/arch.md",
                "--expected-content-hash",
                patch_hash,
                "--old-text",
                "Content",
                "--new-text",
                "Updated Content",
            ]
        )
        == 0
    )
    patch_out = loads_json(capsys.readouterr().out)
    assert isinstance(patch_out, dict)
    assert patch_out["body_omitted"] is True

    assert (
        cli.main(
            [
                "notes",
                "update",
                "--path",
                "Alexandria/arch.md",
                "--title",
                "Architecture Note",
                "--alexandria-type",
                "context",
                "--body-file",
                str(body_file),
                "--upsert",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Combining anchor patch with full-note fields must fail closed without HTTP calls.
    before_conflict = len(recorded)
    assert (
        cli.main(
            [
                "notes",
                "update",
                "--path",
                "Alexandria/arch.md",
                "--expected-content-hash",
                patch_hash,
                "--old-text",
                "Content",
                "--new-text",
                "Updated",
                "--body",
                "conflicting full body",
            ]
        )
        == 1
    )
    assert len(recorded) == before_conflict
    assert "cannot be combined" in capsys.readouterr().err

    assert (
        cli.main(
            [
                "notes",
                "repair",
                "--path",
                "Alexandria/arch.md",
                "--expected-content-hash",
                patch_hash,
                "--frontmatter-file",
                str(fm_file),
            ]
        )
        == 0
    )
    repair_fm_out = loads_json(capsys.readouterr().out)
    assert isinstance(repair_fm_out, dict)
    assert repair_fm_out["body_byte_exact_preserved"] is True
    assert "body_omitted" not in repair_fm_out

    raw_file = tmp_path / "raw.md"
    raw_file.write_text("---\ntitle: Fixed\n---\nBody\n", encoding="utf-8")
    assert (
        cli.main(
            [
                "notes",
                "repair",
                "--path",
                "Alexandria/arch.md",
                "--expected-content-hash",
                patch_hash,
                "--raw-file",
                str(raw_file),
            ]
        )
        == 0
    )
    repair_raw_out = loads_json(capsys.readouterr().out)
    assert isinstance(repair_raw_out, dict)
    assert repair_raw_out["body_omitted"] is True

    moves_file = tmp_path / "moves.json"
    moves_file.write_text(
        '[{"source_path": "a.md", "destination_path": "b.md", "reason": "reorganize"}]',
        encoding="utf-8",
    )
    assert cli.main(["notes", "move-plan", "--moves-file", str(moves_file)]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "notes",
                "move-plan",
                "--moves-file",
                str(moves_file),
                "--apply",
                "--no-reindex",
                "--report-path",
                "reports/move.md",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert [(r.method, r.path) for r in recorded] == [
        ("GET", "/obsidian/notes"),
        ("GET", "/obsidian/notes/note%2F1"),
        ("GET", "/obsidian/notes"),
        ("POST", "/obsidian/notes/create"),
        ("POST", "/obsidian/notes/update"),
        ("POST", "/obsidian/notes/update"),
        ("POST", "/obsidian/notes/repair"),
        ("POST", "/obsidian/notes/repair"),
        ("POST", "/obsidian/vault/move-plan"),
        ("POST", "/obsidian/vault/apply-moves"),
    ]
    assert recorded[0].params == {"path": "Alexandria/test.md"}
    assert recorded[2].params == {"raw": "true", "path": "Alexandria/test.md"}
    assert recorded[3].body == {
        "title": "Architecture Note",
        "body": "# Note Body\nContent\n",
        "alexandria_type": "context",
        "match_by": "path",
        "frontmatter_mode": "merge",
        "tags": ["cli", "stage2"],
        "status": "active",
        "source": "cli",
        "frontmatter": {"owner": "steward"},
        "path": "Alexandria/arch.md",
    }
    assert recorded[4].body == {
        "path": "Alexandria/arch.md",
        "expected_content_hash": patch_hash,
        "replacements": [{"old_text": "Content", "new_text": "Updated Content"}],
    }
    assert recorded[5].body == {
        "title": "Architecture Note",
        "body": "# Note Body\nContent\n",
        "alexandria_type": "context",
        "match_by": "path",
        "frontmatter_mode": "merge",
        "path": "Alexandria/arch.md",
        "upsert": True,
    }
    assert recorded[6].body == {
        "path": "Alexandria/arch.md",
        "expected_content_hash": patch_hash,
        "replacement_frontmatter": {"owner": "steward"},
        "preserve_body_bytes": True,
    }
    assert recorded[9].body == {
        "moves": [
            {
                "source_path": "a.md",
                "destination_path": "b.md",
                "reason": "reorganize",
            }
        ],
        "reindex": False,
        "report_path": "reports/move.md",
    }


def test_graph_cli_workflows_cover_all_care_actions_and_relate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Graph subcommands should route all 7 graph care actions and typed relate mutations."""
    recorded = _install_mock_backend(
        monkeypatch,
        lambda req: (200, {"ok": True, "path": req.path}),
    )

    assert cli.main(["graph", "care", "--action", "projection_status"]) == 0
    capsys.readouterr()
    assert cli.main(["graph", "care", "--action", "rebuild_projection"]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "graph",
                "care",
                "--action",
                "list_issues",
                "--code",
                "BROKEN_LINK",
                "--note-id",
                "n-1",
                "--limit",
                "25",
                "--cursor",
                "cur-1",
            ]
        )
        == 0
    )
    capsys.readouterr()

    relate_file = tmp_path / "relate.json"
    relate_file.write_text(
        '{"source_note_id": "n-1", "target_note_id": "n-2", "relation": "cites", "idempotency_key": "rel-1"}',
        encoding="utf-8",
    )
    assert cli.main(["graph", "relate", "--json-file", str(relate_file)]) == 0
    capsys.readouterr()

    assert [(r.method, r.path) for r in recorded] == [
        ("GET", "/obsidian/graph/projection/status"),
        ("POST", "/obsidian/graph/projection/rebuild"),
        ("GET", "/obsidian/graph/issues"),
        ("POST", "/obsidian/notes/relate"),
    ]
    assert recorded[2].params == {
        "code": "BROKEN_LINK",
        "source_note_id": "n-1",
        "limit": "25",
        "cursor": "cur-1",
    }
    assert recorded[3].body == {
        "source_note_id": "n-1",
        "target_note_id": "n-2",
        "relation": "cites",
        "idempotency_key": "rel-1",
    }


def test_ops_cli_workflows_cover_diagnostics_verify_recover_reindex_and_all_queue_actions(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ops subcommands should route readiness, verify, direct rebuild, reindex, and all 7 queue actions."""
    recorded = _install_mock_backend(
        monkeypatch,
        lambda req: (200, {"ok": True, "path": req.path}),
    )

    assert cli.main(["ops", "readiness"]) == 0
    capsys.readouterr()
    assert cli.main(["ops", "rag-status"]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "ops",
                "verify",
                "--project",
                "proj-a",
                "--report",
                "daily",
                "--date",
                "2026-09-01",
                "--entity",
                "core",
                "--edition",
                "v2",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli.main(["ops", "recover"]) == 0
    capsys.readouterr()

    assert (
        cli.main(
            [
                "ops",
                "reindex",
                "--requested-by",
                "ops-cli",
                "--source-id",
                "nightly",
                "--limit",
                "100",
                "--force",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli.main(["ops", "queue", "--action", "queue_status"]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            ["ops", "queue", "--action", "jobs", "--job-id", "j-1", "--job-id", "j-2"]
        )
        == 0
    )
    capsys.readouterr()
    assert cli.main(["ops", "queue", "--action", "dlq_list", "--limit", "15"]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            ["ops", "queue", "--action", "dlq_inspect", "--entry-id", "job-dead-1"]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(
            [
                "ops",
                "queue",
                "--action",
                "dlq_retry",
                "--entry-id",
                "job-dead-1",
                "--apply",
                "--reason",
                "retry after fix",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert [(r.method, r.path) for r in recorded] == [
        ("GET", "/operations/readiness"),
        ("GET", "/memory/contexts/rag/status"),
        ("POST", "/obsidian/verified-upsert/verify"),
        ("POST", "/obsidian/index/rebuild"),
        ("POST", "/operations/maintenance/embedding-reindex/jobs"),
        ("GET", "/operations/maintenance/queue/status"),
        ("POST", "/operations/maintenance/jobs/batch-status"),
        ("GET", "/operations/maintenance/dead-letters"),
        ("GET", "/operations/maintenance/dead-letters/job-dead-1"),
        ("POST", "/operations/maintenance/dead-letters/job-dead-1/retry"),
    ]
    assert recorded[2].body == {
        "identity": {
            "project": "proj-a",
            "report": "daily",
            "date": "2026-09-01",
            "entity": "core",
            "edition": "v2",
        }
    }
    assert recorded[4].body == {
        "requested_by": "ops-cli",
        "source_id": "nightly",
        "limit": 100,
        "force": True,
    }
    assert recorded[6].body == {"job_ids": ["j-1", "j-2"]}
    assert recorded[9].body == {"dry_run": False, "reason": "retry after fix"}


def test_procedure_review_cli_requires_an_explicit_positive_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An absent or failed gate cannot be treated as an approval."""
    replies = iter(
        ({}, {"ready_for_owner_review": False}, {"ready_for_owner_review": True})
    )
    calls = _install_mock_backend(monkeypatch, lambda _: (200, next(replies)))
    args = [
        "ops",
        "procedure-review",
        "--project",
        "A",
        "--note-id",
        "p1",
        "--expected-source-hash",
        "b" * 64,
    ]
    assert [cli.main(args) for _ in range(3)] == [2, 2, 0]
    assert all(
        call.method == "GET" and call.path == "/memory/contexts/procedure-review"
        for call in calls
    )


def test_cli_error_exit_codes_for_api_failures_invalid_inputs_and_bad_enum_choices(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """API errors, bad JSON/files, and invalid flag combinations should exit non-zero cleanly."""
    _install_mock_backend(
        monkeypatch,
        lambda _req: (409, {"detail": "content_hash mismatch"}),
    )

    assert cli.main(["ops", "readiness"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "content_hash mismatch" in captured.err

    assert cli.main(["notes", "move-plan", "--moves-json", "{invalid"]) == 1
    assert "Invalid JSON" in capsys.readouterr().err

    assert (
        cli.main(
            [
                "compact",
                "edit",
                "--compact-id",
                "cmp-1",
                "--expected-draft-hash",
                "a" * 64,
                "--body-file",
                "/nonexistent/path/for/stage2/test.md",
            ]
        )
        == 1
    )
    assert "Alexandria CLI error" in capsys.readouterr().err

    assert cli.main(["ops", "skill-contract"]) == 2
    assert capsys.readouterr().err != ""

    assert cli.main(["compact", "coverage"]) == 2
    assert capsys.readouterr().err != ""

    assert cli.main(["graph", "care", "--action", "not_a_real_action"]) == 2
    assert capsys.readouterr().err != ""

    assert cli.main(["compact", "readiness", "--mode", "diagnose"]) == 2
    assert capsys.readouterr().err != ""

    assert cli.main(["ops", "queue", "--action", "dlq_reconcile"]) == 2
    assert capsys.readouterr().err != ""

    assert cli.main(["ops", "queue", "--action", "dlq_retire"]) == 2
    assert capsys.readouterr().err != ""

    assert cli.main(["notes", "outcome"]) == 2
    assert capsys.readouterr().err != ""


def test_unified_note_repair_xor_and_retired_http_routes() -> None:
    """Unified POST /obsidian/notes/repair enforces XOR and retired routes stay absent."""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(
        app, base_url="http://localhost", raise_server_exceptions=False
    ) as client:
        neither = client.post(
            "/obsidian/notes/repair",
            json={
                "path": "Alexandria/arch.md",
                "expected_content_hash": "d" * 64,
            },
        )
        both = client.post(
            "/obsidian/notes/repair",
            json={
                "path": "Alexandria/arch.md",
                "expected_content_hash": "d" * 64,
                "raw_content": "---\ntitle: X\n---\nBody\n",
                "replacement_frontmatter": {"title": "X"},
            },
        )
        retired_repair_fm = client.post(
            "/obsidian/notes/repair-frontmatter",
            json={
                "path": "Alexandria/arch.md",
                "expected_content_hash": "d" * 64,
                "replacement_frontmatter": {"title": "X"},
            },
        )
        retired_single_job = client.get("/operations/maintenance/jobs/job-123")
        retired_body_patch = client.patch(
            "/obsidian/notes/body-patch",
            json={
                "path": "Alexandria/arch.md",
                "expected_content_hash": "d" * 64,
                "replacements": [{"old_text": "a", "new_text": "b"}],
            },
        )

    openapi_paths = set(app.openapi()["paths"])
    assert "/obsidian/notes" in openapi_paths
    assert "/obsidian/notes/update" in openapi_paths
    assert "/obsidian/notes/by-path" not in openapi_paths
    assert "/obsidian/notes/raw" not in openapi_paths
    assert "/obsidian/notes/body-patch" not in openapi_paths
    assert neither.status_code == 422
    assert both.status_code == 422
    assert retired_repair_fm.status_code == 404
    assert retired_single_job.status_code == 404
    assert retired_body_patch.status_code == 404
