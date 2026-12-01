"""End-to-end Context change-log delta tests over the real API mutation paths."""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from tests.memory.obsidian_context_seed import (
    create_canonical_context_over_http,
    read_change_log,
)

from app.main import app

_OBSIDIAN_PREFIX = "obsidian:"
_RECORD_KINDS = {"created", "updated", "superseded", "archived", "deleted"}


def _canonical_payload(title: str, body: str, note_id: str) -> dict[str, object]:
    """Build an explicit canonical CONTEXT note-create payload.

    Args:
        title: Note title.
        body: Note body text.
        note_id: Deterministic note identifier.

    Returns:
        JSON payload for the obsidian create endpoint.
    """
    return {
        "title": title,
        "body": body,
        "alexandria_type": "context",
        "id": note_id,
        "match_by": "note_id",
        "status": "active",
        "project": "delta-flow",
        "frontmatter": {"scope": "project"},
    }


def test_canonical_mutations_flow_into_delta_in_order() -> None:
    """create/update/supersede/archive through the API must order the log."""

    superseded_note_id = str(uuid4())
    replacement_note_id = str(uuid4())
    with TestClient(app, raise_server_exceptions=False) as client:
        _, head = read_change_log(client)
        created = client.post(
            "/obsidian/notes/create",
            json=_canonical_payload(
                "Delta canonical A", "# Canonical A\n\nFirst body.", superseded_note_id
            ),
        )
        assert created.status_code == 201, created.text

        updated = client.post(
            "/obsidian/notes",
            json={
                "title": "Delta canonical A",
                "body": "# Canonical A\n\nSecond body with new content.",
                "alexandria_type": "context",
                "id": superseded_note_id,
                "status": "active",
                "project": "delta-flow",
                "frontmatter": {"scope": "project"},
            },
        )
        assert updated.status_code == 201, updated.text

        replacement = client.post(
            "/obsidian/notes/create",
            json=_canonical_payload(
                "Delta canonical B",
                "# Canonical B\n\nReplacement body.",
                replacement_note_id,
            ),
        )
        assert replacement.status_code == 201, replacement.text

        superseded = client.post(
            f"/memory/contexts/{_OBSIDIAN_PREFIX}{superseded_note_id}/supersede",
            json={"replacement_context_id": f"{_OBSIDIAN_PREFIX}{replacement_note_id}"},
        )
        assert superseded.status_code == 200, superseded.text

        archived = client.post(
            f"/memory/contexts/{_OBSIDIAN_PREFIX}{replacement_note_id}/archive",
        )
        assert archived.status_code == 200, archived.text

        entries, _ = read_change_log(client, head)
        repeated_entries, _ = read_change_log(client, head)

    kinds_by_context: dict[str, list[str]] = {}
    for entry in entries:
        assert entry["change_kind"] in _RECORD_KINDS
        assert entry["content_hash"]
        kinds_by_context.setdefault(entry["context_id"], []).append(
            entry["change_kind"]
        )

    assert kinds_by_context[superseded_note_id] == [
        "created",
        "updated",
        "superseded",
    ]
    # The replacement's active->current lifecycle normalization during
    # supersede leaves the note body (and its content hash) unchanged, so it
    # honestly records no "updated" entry; its own transitions are the
    # "created" and later "archived" writes.
    assert kinds_by_context[replacement_note_id] == [
        "created",
        "archived",
    ]

    sequences = [entry["sequence"] for entry in entries]
    assert sequences == sorted(sequences)
    assert len(set(sequences)) == len(sequences)

    repeated = [entry["sequence"] for entry in repeated_entries]
    assert repeated[: len(sequences)] == sequences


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
        body=f"# {title}\n\nArchived through the API.",
        project="delta-flow",
    )
    archived = client.post(f"/memory/contexts/{context_id}/archive")
    assert archived.status_code == 200, archived.text
    return context_id.removeprefix(_OBSIDIAN_PREFIX)


def test_delta_cursor_never_advances_past_undelivered_changes() -> None:
    """A cursor from a committed read must deliver only later mutations."""

    with TestClient(app, raise_server_exceptions=False) as client:
        _, head = read_change_log(client)
        first_id = _create_archived_context(client, "Cursor seed handoff")
        first_entries, cursor = read_change_log(client, head)
        second_id = _create_archived_context(client, "Cursor second handoff")
        second_entries, _ = read_change_log(client, cursor)

    first_ids = {entry["context_id"] for entry in first_entries}
    second_ids = {entry["context_id"] for entry in second_entries}
    assert first_id in first_ids
    assert second_id not in first_ids
    assert second_id in second_ids
    assert first_id not in second_ids
    last_first = max(int(str(entry["sequence"])) for entry in first_entries)
    assert min(int(str(entry["sequence"])) for entry in second_entries) > last_first


def test_delta_reads_do_not_grow_the_change_log() -> None:
    """Repeated delta reads must leave the durable log row count unchanged."""

    with TestClient(app, raise_server_exceptions=False) as client:
        _create_archived_context(client, "Read-only delta handoff")
        counts = []
        for _ in range(3):
            page = client.get("/memory/contexts/retrieval/changes").json()
            counts.append(len(page["entries"]))
            brief = client.post(
                "/memory/contexts/retrieval/brief",
                json={"query": "read only", "limit": 5},
            )
            assert brief.status_code == 200, brief.text
        after_briefs = client.get("/memory/contexts/retrieval/changes").json()

    assert len(set(counts)) == 1
    assert len(after_briefs["entries"]) == counts[0]
