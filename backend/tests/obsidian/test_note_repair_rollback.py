"""Repair rollback respects canonical source ownership after indexing failure."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import anyio
import pytest
from tests.in_process_index_lock import (
    InProcessOnlyLock,
    create_test_index_maintenance_coordinator,
)

from app.obsidian.application.notes.writing import obsidian_note_persistence
from app.obsidian.application.notes.writing.obsidian_note_body_patch import (
    ObsidianNoteBodyPatcher,
)
from app.obsidian.application.notes.writing.obsidian_note_repair import (
    ObsidianNoteRepair,
)
from app.obsidian.infrastructure.markdown.atomic_markdown_write import (
    atomic_write_markdown,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.platform.composition.operations import noop_chunk_mutation_hook
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.compute.native_text_hashing import hash_text
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianValidationError,
    ObsidianWriteConflictError,
)


@pytest.mark.parametrize("parse_failure", [False, True])
@pytest.mark.parametrize("external_edit", [False, True])
def test_raw_repair_rollback_preserves_external_edits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    parse_failure: bool,
    external_edit: bool,
) -> None:
    """Rollback restores owned candidates and rejects source drift on either failure path."""
    relative_path = "Alexandria/Notes/Race.md"
    absolute = tmp_path / relative_path
    absolute.parent.mkdir(parents=True)
    original = (
        "---\nid: race\nalexandria_type: job_plan\ntitle: Race\n---\n\nOriginal\n"
    )
    candidate = original.replace("Original", "Candidate")
    foreign = "External editor content\n"
    absolute.write_text(original, encoding="utf-8")

    def fail_after_persist(
        absolute: Path, document: str, *_args: object, **_kwargs: object
    ) -> None:
        atomic_write_markdown(absolute, document)
        if external_edit:
            atomic_write_markdown(absolute, foreign)
        if parse_failure:
            raise ValueError("index parse failed after source publication")
        return None

    async def unexpected_index_error(_error: object) -> None:
        raise AssertionError("rollback does not record a metadata-index error")

    monkeypatch.setattr(
        obsidian_note_persistence, "persist_existing_cas_and_index", fail_after_persist
    )
    repair = ObsidianNoteRepair(
        repository=object(),
        vault_config_store=ObsidianVaultConfigStore(
            default_vault_path=str(tmp_path),
            default_alexandria_root="Alexandria",
            config_path=None,
        ),
        index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
        record_index_error=unexpected_index_error,
        on_chunks_mutated=noop_chunk_mutation_hook,
    )
    expected_error = (
        ObsidianWriteConflictError if external_edit else ObsidianValidationError
    )
    with pytest.raises(expected_error):
        anyio.run(
            partial(
                repair.repair_note_raw,
                path=relative_path,
                expected_content_hash=hash_text(original),
                raw_content=candidate,
            )
        )
    assert absolute.read_text(encoding="utf-8") == (
        foreign if external_edit else original
    )


def test_single_note_body_patch_and_repairs_use_shared_write_operation(
    tmp_path: Path,
) -> None:
    """Single-note patch and repair paths must use write_operation, not global exclusive locks."""

    class _RecordingCoordinator(IndexMaintenanceCoordinator):
        def __init__(self) -> None:
            super().__init__(
                process_lock=InProcessOnlyLock(), allow_concurrent_writes=True
            )
            self.write_operations: list[str] = []

        @asynccontextmanager
        async def operation(
            self, name: str, wait: bool = False
        ) -> AsyncGenerator[None]:
            del wait
            raise AssertionError(f"unexpected global exclusive lock: {name}")
            yield  # pragma: no cover

        @asynccontextmanager
        async def write_operation(self, name: str) -> AsyncGenerator[None]:
            self.write_operations.append(name)
            async with super().write_operation(name):
                yield

    vault = tmp_path / "vault"
    (vault / "Alexandria").mkdir(parents=True)
    coordinator = _RecordingCoordinator()
    store = ObsidianVaultConfigStore(
        default_vault_path=str(vault),
        default_alexandria_root="Alexandria",
        config_path=None,
    )

    async def ignore_error(_error: object) -> None:
        return None

    patcher = ObsidianNoteBodyPatcher(
        repository=object(),
        vault_config_store=store,
        index_maintenance_coordinator=coordinator,
        record_index_error=ignore_error,
        on_chunks_mutated=noop_chunk_mutation_hook,
    )
    repair = ObsidianNoteRepair(
        repository=object(),
        vault_config_store=store,
        index_maintenance_coordinator=coordinator,
        record_index_error=ignore_error,
        on_chunks_mutated=noop_chunk_mutation_hook,
    )

    async def scenario() -> None:
        with pytest.raises(Exception):
            await patcher.patch_note_body(
                path="Alexandria/missing.md",
                expected_content_hash="a" * 64,
                replacements=[("before", "after")],
            )
        with pytest.raises(Exception):
            await repair.repair_note_raw(
                path="Alexandria/missing.md",
                expected_content_hash="a" * 64,
                raw_content="---\nid: x\n---\n\nbody\n",
            )
        with pytest.raises(Exception):
            await repair.repair_note_frontmatter(
                path="Alexandria/missing.md",
                expected_content_hash="a" * 64,
                replacement_frontmatter={"alexandria_type": "context", "title": "X"},
            )

    anyio.run(scenario)
    assert coordinator.write_operations == [
        "obsidian_body_patch",
        "obsidian_raw_repair",
        "obsidian_frontmatter_repair",
    ]
