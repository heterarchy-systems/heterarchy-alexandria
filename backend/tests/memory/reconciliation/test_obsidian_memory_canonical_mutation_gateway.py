"""Unit tests for the canonical Obsidian reconciliation mutation adapter."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import anyio
from app.memory.application.reconciliation.runtime.obsidian_memory_canonical_mutation_gateway import (
    ObsidianMemoryCanonicalMutationGateway,
)
from app.memory.domain.entities.memory_reconciliation import (
    CanonicalClaim,
    MemoryCandidate,
    MemorySourceReference,
)
from app.memory.domain.event_enum.context_enums import ContextScope
from app.memory.domain.event_enum.reconciliation_enums import MemoryRelationType
from app.obsidian.application.graph.relations.obsidian_graph_relation_targets import (
    _relation_targets,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
    ObsidianRelationType,
)
from app.obsidian.application.service.notes.obsidian_context_lifecycle_service import (
    ObsidianContextLifecycleService,
)
from app.obsidian.application.service.obsidian_service_ports import ObsidianReadPort
from app.obsidian.infrastructure.models import (
    obsidian_index_models as _obsidian_index_models,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.memory import (
    create_obsidian_memory_canonical_mutation_gateway,
)
from app.platform.composition.obsidian import create_obsidian_runtime
from app.shared.exceptions.obsidian_exceptions import ObsidianNotFoundError
from app.shared.infrastructure.database import Database

_OBSIDIAN_MODELS_LOADED = _obsidian_index_models

NOW = datetime(2026, 7, 25, tzinfo=UTC)


class _RecordingCanonicalStore:
    """Record canonical note effects at the injected reader/write/lifecycle seams."""

    def __init__(self) -> None:
        self.notes: dict[str, ObsidianNote] = {}
        self.saved_payloads: list[ObsidianSaveNote] = []
        self.superseded: list[tuple[str, str]] = []

    async def save_note(self, payload: ObsidianSaveNote) -> ObsidianNote:
        self.saved_payloads.append(payload)
        note_id = payload.note_id or "generated-note"
        note = ObsidianNote(
            note_id=note_id,
            relative_path=(
                payload.relative_path or f"Alexandria/Contexts/{note_id}.md"
            ),
            alexandria_type=payload.alexandria_type,
            title=payload.title,
            status=payload.status,
            tags=payload.tags,
            project=payload.project,
            source=payload.source,
            content_hash="content-hash",
            frontmatter=payload.frontmatter,
            body=payload.body,
            index_status=ObsidianIndexStatus.INDEXED,
            error_message=None,
            size_bytes=len(payload.body.encode("utf-8")),
            modified_at=NOW,
            indexed_at=NOW,
        )
        self.notes[note_id] = note
        return note

    async def read_note(self, note_id: str) -> ObsidianNote:
        note = self.notes.get(note_id)
        if note is None:
            raise ObsidianNotFoundError(f"Missing note: {note_id}")
        return note

    async def supersede(
        self,
        note_id: str,
        replacement_note_id: str,
    ) -> tuple[ObsidianNote, ObsidianNote]:
        self.superseded.append((note_id, replacement_note_id))
        return self.notes[note_id], self.notes[replacement_note_id]


def _source(source_id: str) -> MemorySourceReference:
    return MemorySourceReference(
        source_type="user",
        source_id=source_id,
        title=f"Source {source_id}",
        detail_path=f"Contexts/{source_id}.md",
        observed_at=NOW,
    )


def _candidate() -> MemoryCandidate:
    return MemoryCandidate(
        candidate_id="candidate-1",
        title="Storage decision",
        body="heterarchy-alexandria uses PostgreSQL.",
        canonical_claims=(
            CanonicalClaim(
                subject="heterarchy-alexandria",
                predicate="uses",
                object="PostgreSQL",
                scope=ContextScope.PROJECT,
                project="heterarchy-alexandria",
                valid_from=NOW,
            ),
        ),
        scope=ContextScope.PROJECT,
        project="heterarchy-alexandria",
        tags=("memory",),
        source_refs=(_source("source-1"),),
        recorded_at=NOW,
        observed_at=NOW,
        valid_from=NOW,
        valid_to=None,
        requested_lifecycle="active",
        content_hash="candidate-hash",
    )


def _context_note(note_id: str, title: str) -> ObsidianNote:
    return ObsidianNote(
        note_id=note_id,
        relative_path=f"Alexandria/Contexts/{note_id}.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title=title,
        status="active",
        tags=[],
        project="heterarchy-alexandria",
        source="test",
        content_hash=f"hash-{note_id}",
        frontmatter={"scope": "PROJECT", "project": "heterarchy-alexandria"},
        body=title,
        index_status=ObsidianIndexStatus.INDEXED,
        error_message=None,
        size_bytes=len(title.encode("utf-8")),
        modified_at=NOW,
        indexed_at=NOW,
    )


def test_gateway_writes_temporal_claim_and_conflict_frontmatter() -> None:
    async def scenario() -> None:
        store = _RecordingCanonicalStore()
        store.notes["context-old"] = _context_note("context-old", "Old")
        gateway = ObsidianMemoryCanonicalMutationGateway(
            reader=cast(ObsidianReadPort, store),
            save_note=store.save_note,
            context_lifecycle=cast(ObsidianContextLifecycleService, store),
        )

        context_id = await gateway.create_context(
            _candidate(),
            lifecycle_status="pending_review",
            supersedes_context_id="obsidian:context-old",
            conflict_set_ids=("conflict-1",),
            relation=MemoryRelationType.SUPERSEDES,
            related_context_id="obsidian:context-old",
        )

        assert context_id == "obsidian:candidate-1"
        payload = store.saved_payloads[-1]
        assert payload.alexandria_type is AlexandriaNoteType.CONTEXT
        assert payload.status == "pending_review"
        assert payload.frontmatter["scope"] == "PROJECT"
        assert payload.frontmatter["supersedes_context_id"] == "context-old"
        assert payload.frontmatter["conflict_set_ids"] == ["conflict-1"]
        assert payload.frontmatter["valid_from"] == NOW.isoformat()
        assert payload.frontmatter["canonical_claims"]
        assert payload.frontmatter["supersedes"] == [
            {
                "id": "context-old",
                "path": "Alexandria/Contexts/context-old.md",
                "relation": "supersedes",
            }
        ]
        assert await gateway.verify(context_id) is True

    anyio.run(scenario)


def test_gateway_merges_evidence_idempotently_and_preserves_note_identity() -> None:
    async def scenario() -> None:
        store = _RecordingCanonicalStore()
        gateway = ObsidianMemoryCanonicalMutationGateway(
            reader=cast(ObsidianReadPort, store),
            save_note=store.save_note,
            context_lifecycle=cast(ObsidianContextLifecycleService, store),
        )
        context_id = await gateway.create_context(
            _candidate(),
            lifecycle_status="active",
        )

        await gateway.merge_evidence(
            context_id,
            (_source("source-1"), _source("source-2")),
        )
        merged_id = await gateway.merge_evidence(
            context_id,
            (_source("source-2"),),
        )

        assert merged_id == context_id
        payload = store.saved_payloads[-1]
        assert payload.note_id == "candidate-1"
        assert payload.relative_path == "Alexandria/Contexts/candidate-1.md"
        assert payload.frontmatter["evidence_refs"] == [
            "Contexts/source-1.md",
            "Contexts/source-2.md",
        ]
        source_refs = payload.frontmatter["memory_source_refs"]
        assert isinstance(source_refs, list)
        assert len(source_refs) == 2

    anyio.run(scenario)


def test_gateway_translates_source_qualified_supersede_ids() -> None:
    async def scenario() -> None:
        store = _RecordingCanonicalStore()
        old = _candidate()
        store.notes["context-old"] = _context_note("context-old", "Old")
        gateway = ObsidianMemoryCanonicalMutationGateway(
            reader=cast(ObsidianReadPort, store),
            save_note=store.save_note,
            context_lifecycle=cast(ObsidianContextLifecycleService, store),
        )
        await gateway.create_context(old, lifecycle_status="active")

        await gateway.supersede(
            "obsidian:context-old",
            "obsidian:candidate-1",
        )

        assert store.superseded == [("context-old", "candidate-1")]

    anyio.run(scenario)


def test_supersedes_relation_survives_real_note_writer_and_resolves_in_graph(
    tmp_path: Path,
) -> None:
    """The real save normalization must accept the relation the gateway writes."""

    async def scenario() -> ObsidianNote:
        database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
        await database.initialize()
        try:
            async with database.session() as session:
                runtime = create_obsidian_runtime(
                    repository=create_obsidian_index_repositories(session=session),
                    vault_path=str(tmp_path / "vault"),
                    alexandria_root="Alexandria",
                )
                await runtime.notes.save_note(
                    ObsidianSaveNote(
                        note_id="context-old",
                        title="Old",
                        body="Old storage decision.",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        project="heterarchy-alexandria",
                        source="test",
                        frontmatter={
                            "scope": "PROJECT",
                            "context_kind": "MEMORY",
                        },
                    )
                )
                gateway = create_obsidian_memory_canonical_mutation_gateway(runtime)
                context_id = await gateway.create_context(
                    _candidate(),
                    lifecycle_status="active",
                    relation=MemoryRelationType.SUPERSEDES,
                    related_context_id="obsidian:context-old",
                )
                return await runtime.notes.reader.read_note(
                    note_id=context_id.removeprefix("obsidian:")
                )
        finally:
            await database.shutdown()

    note = anyio.run(scenario)

    targets = list(_relation_targets(note.frontmatter["supersedes"], "supersedes"))
    assert [(target.note_id, target.path, target.relation) for target in targets] == [
        (
            "context-old",
            "Alexandria/Contexts/Projects/Old.md",
            ObsidianRelationType.SUPERSEDES,
        )
    ]
