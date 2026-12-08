"""HTTP contract parity tests for compact, notes, graph, and ops CLI workflows."""

from __future__ import annotations

import io
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app import cli
from app.cli import gateways as cli_gateways, maintenance_command_context
from app.cli.gateways import NotesCrudHttpGateway, NotesMaintenanceHttpGateway
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.platform.config.mcp_config import McpApiConfig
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


def test_compact_cli_workflows_cover_readiness_coverage_refresh_get_and_draft_lifecycle(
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
                "--mode",
                "compact",
                "--project",
                "proj-a",
                "--max-compact-age-days",
                "14",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert cli.main(["compact", "readiness", "--mode", "diagnose"]) == 0
    capsys.readouterr()
    assert cli.main(["compact", "readiness", "--mode", "seal"]) == 0
    capsys.readouterr()

    exclusions_file = tmp_path / "exclusions.json"
    exclusions_file.write_text(
        '[{"family": "daily", "date": "2026-09-01"}]',
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "compact",
                "coverage",
                "--project",
                "proj-a",
                "--start-date",
                "2026-09-01",
                "--end-date",
                "2026-09-07",
                "--family",
                "daily",
                "--family",
                "weekly",
                "--not-expected-file",
                str(exclusions_file),
                "--timezone",
                "UTC",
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
        ("GET", "/operations/memory-steward/diagnose"),
        ("GET", "/operations/memory-steward/seal"),
        ("POST", "/obsidian/vault/temporal-coverage"),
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
    assert recorded[3].body == {
        "project": "proj-a",
        "start_date": "2026-09-01",
        "end_date": "2026-09-07",
        "timezone": "UTC",
        "families": ["daily", "weekly"],
        "not_expected": [{"family": "daily", "date": "2026-09-01"}],
    }
    assert recorded[4].body == {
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
    assert recorded[7].params == {
        "limit": "50",
        "offset": "5",
        "project": "proj-a",
        "status": "DRAFT",
    }
    assert recorded[8].body == {
        "markdown_body": "# Edited Draft\nDetails\n",
        "expected_draft_hash": "a" * 64,
    }
    assert recorded[9].body == {
        "markdown_body": "# Stdin Draft\n",
        "expected_draft_hash": "b" * 64,
    }
    assert recorded[11].body == {"expected_review_hash": "c" * 64}


def test_notes_cli_workflows_cover_read_create_update_patch_repair_move_and_outcome(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Notes subcommands should preserve HTTP routes, strip echoed bodies, and reject bad blends."""

    def responder(req: RecordedRequest) -> tuple[int, object]:
        if req.path in {
            "/obsidian/notes/create",
            "/obsidian/notes/body-patch",
            "/obsidian/notes/update",
            "/obsidian/notes/upsert",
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
                "--idempotency-key",
                "idem-create-1",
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
    capsys.readouterr()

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

    outcome_file = tmp_path / "outcome.json"
    outcome_file.write_text(
        '{"operation": "verified_upsert", "idempotency_key": "idem-vu-1"}',
        encoding="utf-8",
    )
    assert cli.main(["notes", "outcome", "--json-file", str(outcome_file)]) == 0
    capsys.readouterr()

    assert [(r.method, r.path) for r in recorded] == [
        ("GET", "/obsidian/notes/by-path"),
        ("GET", "/obsidian/notes/note%2F1"),
        ("GET", "/obsidian/notes/raw"),
        ("POST", "/obsidian/notes/create"),
        ("PATCH", "/obsidian/notes/body-patch"),
        ("POST", "/obsidian/notes/upsert"),
        ("POST", "/obsidian/notes/repair-frontmatter"),
        ("POST", "/obsidian/notes/repair"),
        ("POST", "/obsidian/vault/move-plan"),
        ("POST", "/obsidian/vault/apply-moves"),
        ("POST", "/obsidian/mutations/outcome"),
    ]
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
        "idempotency_key": "idem-create-1",
    }
    assert recorded[4].body == {
        "path": "Alexandria/arch.md",
        "expected_content_hash": patch_hash,
        "replacements": [{"old_text": "Content", "new_text": "Updated Content"}],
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
    assert recorded[10].body == {
        "operation": "verified_upsert",
        "idempotency_key": "idem-vu-1",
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
    assert (
        cli.main(
            [
                "graph",
                "care",
                "--action",
                "list_orphans",
                "--project",
                "proj-a",
                "--limit",
                "10",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(["graph", "care", "--action", "orphan_status", "--note-id", "n-1"])
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(
            [
                "graph",
                "care",
                "--action",
                "acknowledge_orphan",
                "--note-id",
                "n-1",
                "--decision",
                "IGNORED_WITH_REASON",
                "--reason",
                "Intentional standalone index",
                "--acknowledged-by",
                "steward",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(
            [
                "graph",
                "care",
                "--action",
                "suggest_relations",
                "--path",
                "Alexandria/a.md",
                "--limit",
                "80",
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
        ("POST", "/obsidian/graph/orphans"),
        ("POST", "/obsidian/graph/orphans/status"),
        ("POST", "/obsidian/graph/orphans/acknowledge"),
        ("POST", "/obsidian/graph/orphans/suggest-relations"),
        ("POST", "/obsidian/notes/relate"),
    ]
    assert recorded[2].params == {
        "code": "BROKEN_LINK",
        "source_note_id": "n-1",
        "limit": "25",
        "cursor": "cur-1",
    }
    assert recorded[5].body == {
        "note_id": "n-1",
        "decision": "IGNORED_WITH_REASON",
        "acknowledged_by": "steward",
        "reason": "Intentional standalone index",
    }
    assert recorded[6].body == {"limit": 50, "path": "Alexandria/a.md"}
    assert recorded[7].body == {
        "source_note_id": "n-1",
        "target_note_id": "n-2",
        "relation": "cites",
        "idempotency_key": "rel-1",
    }


def test_ops_cli_workflows_cover_diagnostics_verify_recover_reindex_and_all_queue_actions(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ops subcommands should route readiness, verify, recovery, reindex, and all 7 queue actions."""
    recorded = _install_mock_backend(
        monkeypatch,
        lambda req: (200, {"ok": True, "path": req.path}),
    )

    assert cli.main(["ops", "readiness"]) == 0
    capsys.readouterr()
    assert cli.main(["ops", "rag-status"]) == 0
    capsys.readouterr()
    assert cli.main(["ops", "skill-contract"]) == 0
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

    assert cli.main(["ops", "recover", "--trigger", "operator", "--actor", "cli"]) == 0
    capsys.readouterr()
    plan_hash = "e" * 64
    assert (
        cli.main(
            [
                "ops",
                "recover",
                "--apply",
                "--idempotency-key",
                "rec-1",
                "--expected-plan-hash",
                plan_hash,
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert cli.main(["ops", "recover", "--run-id", "run/42"]) == 0
    capsys.readouterr()
    assert cli.main(["ops", "recover", "--reindex-vault"]) == 0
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
        cli.main(["ops", "queue", "--action", "dlq_inspect", "--entry-id", "1700-0"])
        == 0
    )
    capsys.readouterr()
    assert (
        cli.main(["ops", "queue", "--action", "dlq_reconcile", "--entry-id", "1700-0"])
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
                "1700-0",
                "--apply",
                "--reason",
                "retry after fix",
            ]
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
                "dlq_retire",
                "--entry-id",
                "1700-0",
                "--classification",
                "OBSOLETE",
                "--reason",
                "superseded",
                "--retired-by",
                "steward",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert [(r.method, r.path) for r in recorded] == [
        ("GET", "/operations/readiness"),
        ("GET", "/memory/contexts/rag/status"),
        ("GET", "/operations/skills/contract-status"),
        ("POST", "/obsidian/verified-upsert/verify"),
        ("POST", "/operations/recovery/plan"),
        ("POST", "/operations/recovery/runs"),
        ("GET", "/operations/recovery/runs/run%2F42"),
        ("POST", "/obsidian/index/rebuild"),
        ("POST", "/operations/maintenance/embedding-reindex/jobs"),
        ("GET", "/operations/maintenance/queue/status"),
        ("POST", "/operations/maintenance/jobs/batch-status"),
        ("GET", "/operations/maintenance/dead-letters"),
        ("GET", "/operations/maintenance/dead-letters/1700-0"),
        ("POST", "/operations/maintenance/dead-letters/1700-0/reconcile"),
        ("POST", "/operations/maintenance/dead-letters/1700-0/retry"),
        ("POST", "/operations/maintenance/dead-letters/1700-0/retire"),
    ]
    assert recorded[3].body == {
        "identity": {
            "project": "proj-a",
            "report": "daily",
            "date": "2026-09-01",
            "entity": "core",
            "edition": "v2",
        }
    }
    assert recorded[5].body == {
        "trigger": "manual",
        "actor": "Hermes",
        "idempotency_key": "rec-1",
        "expected_plan_hash": plan_hash,
    }
    assert recorded[8].body == {
        "requested_by": "ops-cli",
        "source_id": "nightly",
        "limit": 100,
        "force": True,
    }
    assert recorded[10].body == {"job_ids": ["j-1", "j-2"]}
    assert recorded[14].body == {"dry_run": False, "reason": "retry after fix"}
    assert recorded[15].body == {
        "reason": "superseded",
        "classification": "OBSOLETE",
        "retired_by": "steward",
    }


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

    assert cli.main(["ops", "recover", "--apply", "--idempotency-key", "k1"]) == 1
    assert "expected_plan_hash is required" in capsys.readouterr().err

    assert cli.main(["graph", "care", "--action", "not_a_real_action"]) == 2
    assert capsys.readouterr().err != ""


def test_notes_gateways_split_crud_and_maintenance_responsibilities() -> None:
    """Notes HTTP gateway package should expose cohesive 3-method CRUD and maintenance classes."""
    assert "NotesHttpGateway" not in cli_gateways.__all__
    assert {"NotesCrudHttpGateway", "NotesMaintenanceHttpGateway"} <= set(
        cli_gateways.__all__
    )
    crud_methods = {
        name for name in vars(NotesCrudHttpGateway) if not name.startswith("_")
    }
    maintenance_methods = {
        name for name in vars(NotesMaintenanceHttpGateway) if not name.startswith("_")
    }
    assert crud_methods == {"read_note", "create_note", "update_note"}
    assert maintenance_methods == {"repair_note", "move_plan", "mutation_outcome"}
