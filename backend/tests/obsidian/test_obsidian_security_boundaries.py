"""Security regression tests for canonical Obsidian Context boundaries."""

from __future__ import annotations

import os
from pathlib import Path

import anyio
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.contract_builder import build
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.obsidian.application.notes.frontmatter.obsidian_frontmatter_redaction import (
    frontmatter_contains_secret_field,
    redacted_frontmatter,
)
from app.obsidian.application.notes.obsidian_note_indexer import read_source_text
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSaveNote,
    ObsidianSearchQuery,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexErrorCode,
)
from app.obsidian.infrastructure.markdown.paths import DiscoveredNotePathValidator
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import ObsidianRuntime
from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError
from app.shared.infrastructure.database import Database


async def _service(tmp_path: Path) -> tuple[Database, AsyncSession, ObsidianRuntime]:
    database = Database(
        database_url=os.environ["DATABASE_URL"],
    )
    session = database.session()
    service = create_test_obsidian_runtime(
        repository=create_obsidian_index_repositories(session=session),
        vault_path=str(tmp_path / "vault"),
    )
    return database, session, service


def _raw_context(note_id: str, extra_frontmatter: str, body: str) -> str:
    return (
        "---\n"
        f"id: {note_id}\n"
        "alexandria_type: context\n"
        "title: Security Boundary\n"
        "scope: GLOBAL\n"
        "status: current\n"
        f"{extra_frontmatter}"
        "---\n\n"
        f"# Security Boundary\n\n{body}\n"
    )


def test_false_secret_recording_audit_marker_is_not_treated_as_a_credential() -> None:
    """An exact false audit marker should remain while true/secret fields stay blocked."""
    safe_markdown = _raw_context(
        "ctx_safe_audit",
        "secret_values_recorded: false\n",
        "safe",
    )
    unsafe_markdown = _raw_context(
        "ctx_unsafe_audit",
        "secret_values_recorded: true\n",
        "unsafe",
    )

    redacted, warnings = redacted_frontmatter(
        {
            "secret_values_recorded": False,
            "token": "credential-like-value",
        }
    )

    assert frontmatter_contains_secret_field(safe_markdown) is False
    assert frontmatter_contains_secret_field(unsafe_markdown) is True
    assert redacted == {"secret_values_recorded": False}
    assert warnings == ["potential secret-like frontmatter field was redacted"]


def test_scan_validator_rejects_unsafe_notes_in_already_validated_directory(
    tmp_path: Path,
) -> None:
    """A cached parent cannot authorize a symlink or a blocking pipe."""
    managed = tmp_path / "vault" / "Alexandria"
    managed.mkdir(parents=True)
    safe = managed / "Safe.md"
    safe.write_text("safe", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("external-secret-marker", encoding="utf-8")
    (managed / "Linked.md").symlink_to(outside)
    os.mkfifo(managed / "Pipe.md")
    (managed / "Alias").symlink_to(managed, target_is_directory=True)
    validator = DiscoveredNotePathValidator(tmp_path / "vault", "Alexandria")

    assert validator.validate(safe) == safe.resolve()
    for filename in ("Linked.md", "Pipe.md", "Alias/Safe.md", "../../outside.md"):
        with pytest.raises(ObsidianValidationError, match="PATH_SECURITY_VIOLATION"):
            validator.validate(managed / filename)

    safe.unlink()
    safe.symlink_to(outside)
    with pytest.raises(OSError):
        read_source_text(safe, max_source_bytes=128)


def test_reindex_rejects_symlinked_markdown_without_reading_external_content(
    tmp_path: Path,
) -> None:
    """Vault scans must not index Markdown reached through a symlink."""

    async def scenario() -> tuple[list[ObsidianIndexErrorCode], list[str]]:
        database, session, service = await _service(tmp_path)
        external = tmp_path / "outside.md"
        external.write_text(
            _raw_context("ctx_external", "", "external-secret-marker"),
            encoding="utf-8",
        )
        managed = tmp_path / "vault" / "Alexandria" / "Contexts"
        managed.mkdir(parents=True)
        (managed / "Outside.md").symlink_to(external)
        try:
            rebuilt = await service.vault.reindex()
            hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="external-secret-marker",
                    limit=5,
                    alexandria_type=None,
                    project=None,
                ),
                refresh=False,
            )
            return [detail.error_code for detail in rebuilt.error_details], [
                hit.note.note_id for hit in hits
            ]
        finally:
            await session.close()
            await database.shutdown()

    error_codes, note_ids = anyio.run(scenario)

    assert error_codes == [ObsidianIndexErrorCode.PATH_SECURITY_VIOLATION]
    assert note_ids == []


def test_unique_atomic_note_write_ignores_preplaced_predictable_temp_symlink(
    tmp_path: Path,
) -> None:
    """Save and archive must not follow an attacker-controlled .md.tmp path."""

    async def scenario() -> tuple[str, str]:
        database, session, service = await _service(tmp_path)
        directory = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
        directory.mkdir(parents=True)
        sentinel = tmp_path / "outside-sentinel.txt"
        sentinel.write_text("unchanged", encoding="utf-8")
        predictable_temp = directory / "Safe.md.tmp"
        predictable_temp.symlink_to(sentinel)
        try:
            saved = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    note_id="ctx_atomic_safe",
                    title="Atomic Safe",
                    body="# Atomic Safe\n\nDurable content",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    relative_path="Alexandria/Contexts/Projects/Safe.md",
                    project="project-a",
                    status="current",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            await service.context_lifecycle.mark_superseded(
                saved.note_id,
                "ctx_atomic_replacement",
            )
            return sentinel.read_text(encoding="utf-8"), predictable_temp.read_text(
                encoding="utf-8"
            )
        finally:
            await session.close()
            await database.shutdown()

    sentinel_text, symlink_target_text = anyio.run(scenario)

    assert sentinel_text == "unchanged"
    assert symlink_target_text == "unchanged"


def test_secret_named_frontmatter_is_removed_on_save_and_quarantined_on_reindex(
    tmp_path: Path,
) -> None:
    """Secret-like keys must never reach canonical Markdown or the search index."""

    async def scenario() -> tuple[str, list[ObsidianIndexErrorCode], list[str], str]:
        database, session, service = await _service(tmp_path)
        try:
            saved = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    note_id="ctx_redacted_secret",
                    title="Redacted Secret",
                    body="# Redacted Secret\n\nSafe body",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    relative_path="Alexandria/Contexts/Redacted.md",
                    status="current",
                    frontmatter={"scope": "GLOBAL", "password": "hunter2"},
                ),
            )
            saved_text = (tmp_path / "vault" / saved.relative_path).read_text(
                encoding="utf-8"
            )
            raw_path = tmp_path / "vault" / "Alexandria" / "Contexts" / "Raw.md"
            raw_path.write_text(
                _raw_context("ctx_raw_secret", "token: abc123456789\n", "safe"),
                encoding="utf-8",
            )
            rebuilt = await service.vault.reindex()
            hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="abc123456789", limit=5, alexandria_type=None, project=None
                ),
                refresh=False,
            )
            status = await service.vault.status()
            messages = " ".join(error.error_message for error in status.index_errors)
            return (
                saved_text,
                [detail.error_code for detail in rebuilt.error_details],
                [hit.note.note_id for hit in hits],
                messages,
            )
        finally:
            await session.close()
            await database.shutdown()

    saved_text, error_codes, note_ids, messages = anyio.run(scenario)

    assert "password" not in saved_text
    assert "hunter2" not in saved_text
    assert ObsidianIndexErrorCode.FRONTMATTER_SECRET_DETECTED in error_codes
    assert note_ids == []
    assert "abc123456789" not in messages


def test_duplicate_lifecycle_key_and_raw_invalid_enum_are_safely_quarantined(
    tmp_path: Path,
) -> None:
    """Ambiguous lifecycle and malicious enum input must not leak or index."""

    async def scenario() -> tuple[list[ObsidianIndexErrorCode], str]:
        database, session, service = await _service(tmp_path)
        directory = tmp_path / "vault" / "Alexandria" / "Contexts"
        directory.mkdir(parents=True)
        (directory / "Duplicate.md").write_text(
            _raw_context("ctx_duplicate_status", "status: active\n", "safe"),
            encoding="utf-8",
        )
        raw_secret = "token-should-not-be-reflected"
        (directory / "Invalid Type.md").write_text(
            "---\n"
            "id: ctx_invalid_type\n"
            f"alexandria_type: {raw_secret}\n"
            "---\n\n# Invalid\n",
            encoding="utf-8",
        )
        try:
            rebuilt = await service.vault.reindex()
            status = await service.vault.status()
            serialized_messages = " ".join(
                error.error_message for error in status.index_errors
            )
            return [detail.error_code for detail in rebuilt.error_details], (
                serialized_messages
            )
        finally:
            await session.close()
            await database.shutdown()

    error_codes, messages = anyio.run(scenario)

    assert error_codes.count(ObsidianIndexErrorCode.FRONTMATTER_PARSE_ERROR) == 2
    assert "token-should-not-be-reflected" not in messages


def test_skill_mirror_frontmatter_preserves_repo_path_and_sha256_while_redacting_secrets() -> (
    None
):
    """Canonical skill mirror metadata survives redaction while secret hashes stay blocked."""
    digest = "a1b2c3d4" * 8
    safe_skill_meta = {
        "repo_path": "skills_alexandria/alexandria-current-refresh/SKILL.md",
        "skill_source_hash": digest,
        "skill_published_body_hash": digest,
    }
    redacted, warnings = redacted_frontmatter(safe_skill_meta)
    assert redacted == safe_skill_meta
    assert warnings == []

    # Secret-named *_hash fields, non-hex hashes, and base64 slash tokens must still redact.
    unsafe_redacted, unsafe_warnings = redacted_frontmatter(
        {
            "secret_hash": digest,
            "password_hash": digest,
            "skill_source_hash": "g" * 64,
            "repo_path": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9/abcdef1234567890abcdef",
        }
    )
    assert "secret_hash" not in unsafe_redacted
    assert "password_hash" not in unsafe_redacted
    assert unsafe_redacted["skill_source_hash"] == "<REDACTED_LONG_VALUE>"
    assert unsafe_redacted["repo_path"] == "<REDACTED_LONG_VALUE>"
    assert unsafe_warnings
