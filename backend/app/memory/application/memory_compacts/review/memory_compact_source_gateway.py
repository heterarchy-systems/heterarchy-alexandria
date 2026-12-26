"""Compact source observations dispatch only to existing canonical source owners."""

from functools import partial
from hashlib import sha256

from pydantic import TypeAdapter

from app.memory.application.contexts.records.context_service_ports import (
    ContextReadinessPort,
)
from app.memory.application.integration.obsidian_context_read_mapper import (
    context_record_from_obsidian_note,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_signature import (
    body_hash,
)
from app.memory.application.memory_compacts.review.memory_compact_review_contracts import (
    MemoryCompactFreshnessReader,
    MemoryCompactSourceObservation,
)
from app.memory.application.memory_compacts.review.memory_compact_review_evidence import (
    stale_reasons,
)
from app.memory.application.memory_compacts.review.memory_compact_source_reader import (
    read_current_source_observations,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    context_is_current,
)
from app.memory.domain.entities.context_read_models import RagDependencyHealth
from app.memory.domain.entities.memory_compact import (
    MemoryCompact,
    MemoryCompactSourceRef,
)
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.memory.domain.repositories.memory_compacts.memory_compact_query_repository import (
    IMemoryCompactQueryRepository,
)
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
)
from app.shared.serialization.orjson_codec import dumps_canonical_json
from app.shared.types.extra_types import JSONObject, JSONValue

_RAG = TypeAdapter(RagDependencyHealth)
_MAX_REVIEW_COMPACTS = 32
_MAX_SOURCE_REFS = 128
type _CheckedCompacts = dict[str, MemoryCompactSourceObservation | None]


class CanonicalMemoryCompactSourceReader:
    """Acquire current facts/revisions without trusting caller observation fields."""

    def __init__(
        self,
        obsidian: ObsidianNoteReader,
        context_health: ContextReadinessPort,
        compacts: IMemoryCompactQueryRepository,
        freshness_reader: MemoryCompactFreshnessReader,
    ) -> None:
        """Bind existing source owners.

        Args:
            context_health: Context embedding readiness owner.
        """
        self._obsidian = obsidian
        self._context_health = context_health
        self._compacts = compacts
        self._freshness_reader = freshness_reader

    async def current_freshness(self, compact: MemoryCompact) -> str | None:
        """Return a warning for decisions outside the documented coverage."""
        return await self._freshness_reader(compact)

    async def observations(
        self, compact: MemoryCompact
    ) -> tuple[MemoryCompactSourceObservation, ...]:
        """Validate the entire dependency chain within this review only."""
        return await self._read_sources(compact, {compact.id: None})

    async def _read_sources(
        self, compact: MemoryCompact, checked: _CheckedCompacts
    ) -> tuple[MemoryCompactSourceObservation, ...]:
        if compact.source_count > _MAX_SOURCE_REFS:
            return tuple(self._unavailable(ref) for ref in compact.source_refs)
        ids = tuple(
            dict.fromkeys(
                note_id
                for ref in compact.source_refs
                if (note_id := ref.obsidian_note_id) is not None
            )
        )
        notes = await self._obsidian.verified_indexed_sources(ids) if ids else {}
        return await read_current_source_observations(
            compact=compact,
            source_reader=partial(
                self._observe,
                expected_project=compact.project,
                notes=notes,
                checked=checked,
            ),
        )

    async def _observe(
        self,
        source: MemoryCompactSourceRef,
        notes: dict[str, ObsidianNote],
        expected_project: str | None,
        checked: _CheckedCompacts,
    ) -> MemoryCompactSourceObservation:
        """Return exact source evidence or explicit unavailable state."""
        kind = source.source_type.casefold()
        if (note_id := source.obsidian_note_id) is not None:
            note = notes.get(note_id)
            if note is None:
                return self._unavailable(source)
            allowed = {
                note.relative_path,
                f"/obsidian/notes/{note_id}",
                f"/memory/contexts/obsidian:{note_id}",
                f"context:obsidian:{note_id}",
            }
            if source.detail_path not in allowed:
                return self._unavailable(source)
            scope = "PROJECT" if note.project is not None else "GLOBAL"
            visibility = str(note.frontmatter.get("visibility", scope)).strip().upper()
            if (
                note.index_status is not ObsidianIndexStatus.INDEXED
                or (note.project is not None and note.project != expected_project)
                or not note.is_shared_source(note.project)
                or (
                    note.alexandria_type is AlexandriaNoteType.CONTEXT
                    and not context_is_current(
                        context_record_from_obsidian_note(note, verify_body_hash=False)
                    )
                )
            ):
                return self._unavailable(source)
            return self._observed(
                source,
                note.content_hash,
                note.source_hash or note.content_hash,
                scope=scope,
                visibility=visibility,
            )
        if kind == "memory_compact":
            if source.detail_path != f"/memory/compacts/{source.source_id}":
                return self._unavailable(source)
            if source.source_id in checked:
                return checked[source.source_id] or self._unavailable(source)
            if len(checked) >= _MAX_REVIEW_COMPACTS:
                return self._unavailable(source)
            # An in-progress entry breaks cycles, including a reference to the root.
            checked[source.source_id] = None
            previous = await self._compacts.get(source.source_id)
            if (
                previous is None
                or previous.project != expected_project
                or previous.status
                not in (MemoryCompactStatus.CURRENT, MemoryCompactStatus.SUPERSEDED)
                or not previous.source_refs
                or previous.reviewed_body_hash != body_hash(previous.markdown_body)
            ):
                return self._unavailable(source)
            children = await self._read_sources(previous, checked)
            if stale_reasons(previous.source_refs, children):
                return self._unavailable(source)
            observed = self._compact_observation(source, previous, children)
            checked[source.source_id] = observed
            return observed
        if kind == "memory_steward_readiness" and source.detail_path in (
            "/operations/memory-steward/readiness",
            "/memory/contexts/rag/status + /memory/compacts/current",
        ):
            health = await self._context_health.rag_health_with_index_status()
            fingerprint = sha256(_RAG.dump_json(health)).hexdigest()
            return self._observed(
                source, fingerprint, fingerprint, scope=None, visibility=None
            )
        return self._unavailable(source)

    def _compact_observation(
        self,
        source: MemoryCompactSourceRef,
        compact: MemoryCompact,
        children: tuple[MemoryCompactSourceObservation, ...],
    ) -> MemoryCompactSourceObservation:
        # Promotion changes CURRENT to SUPERSEDED without changing the evidence.
        revisions: list[JSONValue] = [
            [item.source_id, item.detail_path, item.source_revision]
            for item in children
        ]
        revision: JSONObject = {
            "id": compact.id,
            "body": compact.markdown_body,
            "project": compact.project,
            "covered_from": compact.covered_from.isoformat(),
            "covered_to": compact.covered_to.isoformat(),
            "source_refs": revisions,
        }
        return self._observed(
            source,
            body_hash(compact.markdown_body),
            sha256(dumps_canonical_json(revision)).hexdigest(),
            scope=None,
            visibility=None,
        )

    @staticmethod
    def _observed(
        source: MemoryCompactSourceRef,
        content_hash: str,
        revision: str,
        *,
        scope: str | None,
        visibility: str | None,
    ) -> MemoryCompactSourceObservation:
        """Build an available source observation with current hash and revision."""
        return MemoryCompactSourceObservation(
            source_id=source.source_id,
            detail_path=source.detail_path,
            current_source_hash=content_hash,
            source_revision=revision,
            source_scope=scope,
            source_visibility=visibility,
            unavailable_reason=None,
        )

    @staticmethod
    def _unavailable(
        source: MemoryCompactSourceRef,
    ) -> MemoryCompactSourceObservation:
        """Build an unavailable source observation with an explicit reason code.

        Args:
            source: Declared source reference that could not be verified.
        """
        return MemoryCompactSourceObservation(
            source_id=source.source_id,
            detail_path=source.detail_path,
            available=False,
            unavailable_reason="source_unavailable",
            current_source_hash=None,
            source_revision=None,
            source_scope=None,
            source_visibility=None,
        )
