"""Router contract tests for the Context change-log delta endpoints."""

from __future__ import annotations

from base64 import urlsafe_b64encode
from json import dumps
from pathlib import Path

from fastapi.testclient import TestClient
from tests.memory.obsidian_context_seed import (
    create_canonical_context_over_http,
    read_change_log,
)

from app.main import app


def _create_archived_context(client: TestClient, title: str) -> str:
    """Create one canonical Context and archive it through the API.

    Args:
        client: Test client bound to the application under test.
        title: Context title.

    Returns:
        Canonical note identifier recorded in the change log.
    """
    context_id = create_canonical_context_over_http(
        client,
        title=title,
        body=f"# {title}\n\nArchived for the delta route.",
        project="delta-route",
    )
    archived = client.post(f"/memory/contexts/{context_id}/archive")
    assert archived.status_code == 200, archived.text
    return context_id.removeprefix("obsidian:")


def _foreign_scope_token() -> str:
    """Encode a structurally valid cursor token bound to a foreign scope.

    Returns:
        Encoded opaque token with a foreign scope string.
    """
    payload = dumps({"v": 1, "scope": "other-consumer", "last_sequence": 0})
    return urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def test_context_changes_route_returns_entries_after_archive(tmp_path: Path) -> None:
    """The delta route should expose change entries with bounded pagination."""
    del tmp_path

    with TestClient(app, raise_server_exceptions=False) as client:
        _, head = read_change_log(client)
        note_id = _create_archived_context(client, "Delta route handoff")
        second_note_id = _create_archived_context(client, "Delta route second")
        paged = client.get(
            "/memory/contexts/retrieval/changes",
            params={"cursor_token": head, "max_rows": 1},
        )
        body_page = client.post(
            "/memory/contexts/retrieval/changes",
            json={"cursor_token": head, "max_rows": 2},
        )
        entries, _ = read_change_log(client, head)

    assert paged.status_code == 200
    paged_payload = paged.json()
    assert paged_payload["has_more"] is True
    assert paged_payload["next_cursor"]
    assert len(paged_payload["entries"]) == 1
    assert len(paged_payload["entries"][0]["content_hash"]) == 64
    assert paged_payload["entries"][0]["sequence"] >= 1

    assert body_page.status_code == 200
    assert len(body_page.json()["entries"]) == 2

    assert [
        (entry["context_id"], entry["change_kind"])
        for entry in entries
        if entry["context_id"] in {note_id, second_note_id}
    ] == [
        (note_id, "created"),
        (note_id, "archived"),
        (second_note_id, "created"),
        (second_note_id, "archived"),
    ]


def test_context_changes_route_maps_cursor_errors_typed(tmp_path: Path) -> None:
    """Corrupt cursors map to 400 and foreign-scope cursors map to 409."""
    del tmp_path

    with TestClient(app, raise_server_exceptions=False) as client:
        corrupt = client.get(
            "/memory/contexts/retrieval/changes", params={"cursor_token": "@@@"}
        )
        foreign = client.get(
            "/memory/contexts/retrieval/changes",
            params={"cursor_token": _foreign_scope_token()},
        )
        body_corrupt = client.post(
            "/memory/contexts/retrieval/changes", json={"cursor_token": "@@@"}
        )

    assert corrupt.status_code == 400
    assert foreign.status_code == 409
    assert body_corrupt.status_code == 400
