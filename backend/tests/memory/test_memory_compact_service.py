"""Memory Compact service behavior tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from tests.contract_builder import build
from tests.in_process_index_lock import create_test_index_maintenance_coordinator
from tests.memory.compact_source_fixture import DeterministicCompactSourceReader

from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryCompactStatus,
)
from app.memory.domain.repositories.memory_compacts.memory_compact_repository_contracts import (
    MemoryCompactCreate,
    MemoryCompactSourceRefCreate,
)
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.shared.exceptions.memory_compact_exceptions import (
    MemoryCompactValidationError,
)


def _service(
    vault_path: Path,
    source_hashes: dict[str, str] | None = None,
) -> MemoryCompactService:
    return MemoryCompactService(
        repository=ObsidianMemoryCompactRepository(
            vault_path=vault_path,
            relative_dir="Alexandria/Memory Compacts",
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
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


def _source_ref(
    source_id: str = "ctx-1",
    *,
    source_hash: str | None = None,
) -> MemoryCompactSourceRefCreate:
    return MemoryCompactSourceRefCreate(
        source_type="CONTEXT",
        source_id=source_id,
        title="Context source",
        detail_path=f"/memory/contexts/{source_id}",
        source_hash=source_hash,
    )


def _compact_body(
    *,
    covered_from: datetime = datetime(2026, 5, 1, tzinfo=UTC),
    covered_to: datetime = datetime(2026, 5, 10, tzinfo=UTC),
    project: str = "heterarchy-alexandria",
) -> str:
    return f"""## Durable Decisions
- Keep this compact as the current project summary.

## Current State
- Durable summary is current, scoped, and ready for follow-up work.

## Risks and Blockers
- No active blockers; validation risk is tracked through source refs.

## Next Actions
- Continue from this compact.

## Coverage
- covered_from: {covered_from.isoformat()}
- covered_to: {covered_to.isoformat()}
- project: {project}

## Evidence Summary
- Context source supports the compact claims.
"""


def _create(status: MemoryCompactStatus) -> MemoryCompactCreate:
    return build(
        MemoryCompactCreate,
        project="heterarchy-alexandria",
        covered_from=datetime(2026, 5, 1, tzinfo=UTC),
        covered_to=datetime(2026, 5, 10, tzinfo=UTC),
        markdown_body=_compact_body(),
        status=status,
        source_refs=[_source_ref()],
    )


def test_memory_compact_writes_obsidian_property_links_for_note_sources(
    tmp_path: Path,
) -> None:
    """Structured refs stay lossless while Obsidian receives a flat link list."""

    async def scenario() -> str:
        service = _service(tmp_path / "vault")
        payload = _create(MemoryCompactStatus.CURRENT)
        payload = build(
            MemoryCompactCreate,
            project=payload.project,
            covered_from=payload.covered_from,
            covered_to=payload.covered_to,
            markdown_body=payload.markdown_body,
            status=payload.status,
            source_refs=[
                MemoryCompactSourceRefCreate(
                    source_type="obsidian_note",
                    source_id="ctx-source",
                    title="Source",
                    detail_path="Alexandria/Contexts/Source.md",
                    source_hash=None,
                )
            ],
        )
        compact = await service.create(payload)
        return _compact_note_path(tmp_path / "vault", compact.id).read_text(
            encoding="utf-8"
        )

    note = anyio.run(scenario)

    assert "source_ref_links:\n  - '[[Alexandria/Contexts/Source]]'" in note
    assert '"source_id":"ctx-source"' in note


def test_memory_compact_current_supersede_is_isolated_by_project(
    tmp_path: Path,
) -> None:
    """New CURRENT compacts should supersede only the matching project."""

    async def scenario() -> tuple[str, str, str, str, str, str, str]:
        service = _service(tmp_path / "vault")
        project_a_first = await service.create(_create(MemoryCompactStatus.CURRENT))
        project_b = await service.create(
            build(
                MemoryCompactCreate,
                project="other-project",
                covered_from=datetime(2026, 5, 1, tzinfo=UTC),
                covered_to=datetime(2026, 5, 10, tzinfo=UTC),
                markdown_body=_compact_body(project="other-project"),
                status=MemoryCompactStatus.CURRENT,
                source_refs=[_source_ref("ctx-project-b")],
            )
        )
        default_project = await service.create(
            build(
                MemoryCompactCreate,
                project=None,
                covered_from=datetime(2026, 5, 1, tzinfo=UTC),
                covered_to=datetime(2026, 5, 10, tzinfo=UTC),
                markdown_body=_compact_body(project="default"),
                status=MemoryCompactStatus.CURRENT,
                source_refs=[_source_ref("ctx-default")],
            )
        )
        await service.create(
            build(
                MemoryCompactCreate,
                project="heterarchy-alexandria",
                covered_from=datetime(2026, 5, 11, tzinfo=UTC),
                covered_to=datetime(2026, 5, 15, tzinfo=UTC),
                markdown_body=_compact_body(
                    covered_from=datetime(2026, 5, 11, tzinfo=UTC),
                    covered_to=datetime(2026, 5, 15, tzinfo=UTC),
                ),
                status=MemoryCompactStatus.CURRENT,
                source_refs=[_source_ref("ctx-project-a-2")],
            )
        )

        loaded_a_first = await service.get(project_a_first.id)
        loaded_project_b = await service.get(project_b.id)
        loaded_default = await service.get(default_project.id)
        current_b = await service.current(project="other-project")
        current_default = await service.current(project=None)

        return (
            loaded_a_first.status.value,
            loaded_project_b.status.value,
            loaded_default.status.value,
            project_b.id,
            current_b.id,
            default_project.id,
            current_default.id,
        )

    (
        a_status,
        b_status,
        default_status,
        project_b_id,
        current_b_id,
        default_id,
        current_default_id,
    ) = anyio.run(scenario)

    assert a_status == "SUPERSEDED"
    assert b_status == "CURRENT"
    assert default_status == "CURRENT"
    assert current_b_id == project_b_id
    assert current_default_id == default_id


def test_memory_compact_service_rejects_blank_source_ref_fields(
    tmp_path: Path,
) -> None:
    """Source refs should be complete even outside the HTTP schema boundary."""

    async def scenario() -> None:
        service = _service(tmp_path / "vault")
        with pytest.raises(MemoryCompactValidationError, match="source ref"):
            await service.create(
                build(
                    MemoryCompactCreate,
                    project="heterarchy-alexandria",
                    covered_from=datetime(2026, 5, 1, tzinfo=UTC),
                    covered_to=datetime(2026, 5, 10, tzinfo=UTC),
                    markdown_body=_compact_body(),
                    status=MemoryCompactStatus.CURRENT,
                    source_refs=[
                        MemoryCompactSourceRefCreate(
                            source_type="CONTEXT",
                            source_id=" ",
                            title="Context source",
                            detail_path="/memory/contexts/ctx-1",
                            source_hash=None,
                        )
                    ],
                )
            )

    anyio.run(scenario)


def test_memory_compact_service_create_current_requires_evidence_summary_ref_link(
    tmp_path: Path,
) -> None:
    """CURRENT evidence summary should name the source ref supporting claims."""

    async def scenario() -> str:
        service = _service(tmp_path / "vault")
        body = _compact_body().replace(
            "- Context source supports the compact claims.",
            "- External notes support this compact.",
        )
        with pytest.raises(MemoryCompactValidationError) as exc_info:
            await service.create(
                build(
                    MemoryCompactCreate,
                    project="heterarchy-alexandria",
                    covered_from=datetime(2026, 5, 1, tzinfo=UTC),
                    covered_to=datetime(2026, 5, 10, tzinfo=UTC),
                    markdown_body=body,
                    status=MemoryCompactStatus.CURRENT,
                    source_refs=[_source_ref("ctx-evidence-link")],
                )
            )
        return str(exc_info.value)

    error_message = anyio.run(scenario)

    assert error_message == (
        "Current memory compact review failed: "
        "needs_revision: improve_evidence_completeness"
    )


def test_memory_compact_service_create_current_requires_passing_review(
    tmp_path: Path,
) -> None:
    """CURRENT creation should fail closed when the review rubric is blocked."""

    async def scenario() -> str:
        service = _service(tmp_path / "vault")
        with pytest.raises(MemoryCompactValidationError) as exc_info:
            await service.create(
                build(
                    MemoryCompactCreate,
                    project="heterarchy-alexandria",
                    covered_from=datetime(2026, 5, 1, tzinfo=UTC),
                    covered_to=datetime(2026, 5, 10, tzinfo=UTC),
                    markdown_body=_compact_body(),
                    status=MemoryCompactStatus.CURRENT,
                    source_refs=[
                        MemoryCompactSourceRefCreate(
                            source_type="CONTEXT",
                            source_id="ctx-broken",
                            title="Broken context source",
                            detail_path="broken:/memory/contexts/ctx-broken",
                            source_hash=None,
                        )
                    ],
                )
            )
        return str(exc_info.value)

    error_message = anyio.run(scenario)

    assert error_message == (
        "Current memory compact review failed: blocked: source_ref_broken:ctx-broken"
    )


def test_current_memory_compact_requires_source_refs(tmp_path: Path) -> None:
    """Current compacts should not be accepted without source refs."""

    async def scenario() -> None:
        service = _service(tmp_path / "vault")
        with pytest.raises(MemoryCompactValidationError, match="source refs"):
            await service.create(
                build(
                    MemoryCompactCreate,
                    project="heterarchy-alexandria",
                    covered_from=datetime(2026, 5, 1, tzinfo=UTC),
                    covered_to=datetime(2026, 5, 10, tzinfo=UTC),
                    markdown_body=_compact_body(),
                    status=MemoryCompactStatus.CURRENT,
                    source_refs=[],
                )
            )

    anyio.run(scenario)


def test_memory_compact_service_deduplicates_same_id_lifecycle_notes(
    tmp_path: Path,
) -> None:
    """Compact list/get should expose one lifecycle state per durable compact id."""

    async def scenario() -> tuple[int, list[tuple[str, MemoryCompactStatus]], str]:
        vault = tmp_path / "vault"
        notes_dir = vault / "Alexandria" / "Memory Compacts" / "2026" / "07"
        notes_dir.mkdir(parents=True)
        (notes_dir / "old-current-copy.md").write_text(
            """---
alexandria_type: memory_compact
id: duplicate-compact
project: heterarchy-alexandria
status: CURRENT
created_at: 2026-07-15T00:00:00Z
updated_at: 2026-07-15T01:00:00Z
covered_from: 2026-07-15T00:00:00Z
covered_to: 2026-07-15T01:00:00Z
---
# Duplicate Compact

Old current copy.
""",
            encoding="utf-8",
        )
        (notes_dir / "duplicate-compact.md").write_text(
            """---
alexandria_type: memory_compact
id: duplicate-compact
project: heterarchy-alexandria
status: ARCHIVED
created_at: 2026-07-15T00:00:00Z
updated_at: 2026-07-15T02:00:00Z
covered_from: 2026-07-15T00:00:00Z
covered_to: 2026-07-15T01:00:00Z
archived_at: 2026-07-15T02:00:00Z
---
# Duplicate Compact

Archived lifecycle copy.
""",
            encoding="utf-8",
        )
        service = _service(vault)
        current = await service.create(
            build(
                MemoryCompactCreate,
                project="heterarchy-alexandria",
                covered_from=datetime(2026, 7, 16, tzinfo=UTC),
                covered_to=datetime(2026, 7, 16, 1, tzinfo=UTC),
                markdown_body=_compact_body(
                    covered_from=datetime(2026, 7, 16, tzinfo=UTC),
                    covered_to=datetime(2026, 7, 16, 1, tzinfo=UTC),
                ),
                status=MemoryCompactStatus.CURRENT,
                source_refs=[_source_ref("ctx-new")],
            )
        )

        duplicate = await service.get("duplicate-compact")
        listed, total = await service.list_compacts(
            project="heterarchy-alexandria",
            status=None,
            covered_after=None,
            covered_before=None,
        )

        assert duplicate.status is MemoryCompactStatus.ARCHIVED
        return total, [(item.id, item.status) for item in listed], current.id

    total, listed, current_id = anyio.run(scenario)

    assert total == 2
    assert listed[0] == (current_id, MemoryCompactStatus.CURRENT)
    assert listed[1:] == [("duplicate-compact", MemoryCompactStatus.ARCHIVED)]
