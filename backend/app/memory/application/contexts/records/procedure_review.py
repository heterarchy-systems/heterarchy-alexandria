"""Read-only evidence gate for reviewing a procedural memory candidate."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.memory.application.integration.obsidian_context_read_mapper import (
    context_record_from_obsidian_note,
)
from app.memory.application.retrieval.context_retrieval_metadata import (
    provenance_metadata,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    context_is_current,
)
from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.event_enum.context_enums import ContextKind, MemoryFunction
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
)

_EVIDENCE_REF = re.compile(r"obsidian:([^#\s]{1,255})#sha256:([0-9a-f]{64})")


@dataclass(frozen=True, slots=True)
class ProcedureReview:
    """Evidence-only result before an owner reviews a procedure candidate."""

    ready_for_owner_review: bool
    reasons: tuple[str, ...]
    independent_runs: int
    factual_sources: int


_UNAVAILABLE = ProcedureReview(False, ("source_unavailable_or_changed",), 0, 0)


async def review_procedure(
    reader: ObsidianNoteReader,
    project: str,
    note_id: str,
    expected_source_hash: str,
) -> ProcedureReview:
    """Verify one candidate and its references with two bounded source reads."""
    candidates = await reader.verified_indexed_sources((note_id,))
    candidate = _checked_source(candidates.get(note_id), project, expected_source_hash)
    if candidate is None:
        return _UNAVAILABLE
    if candidate.memory_function is not MemoryFunction.PROCEDURAL:
        return ProcedureReview(False, ("candidate_not_procedural",), 0, 0)
    refs = provenance_metadata(candidate).evidence_refs
    if not 3 <= len(refs) <= 16:
        return _UNAVAILABLE
    pins: dict[str, str] = {}
    for ref in refs:
        match = _EVIDENCE_REF.fullmatch(ref)
        if not match or match[1] == note_id or match[1] in pins:
            return _UNAVAILABLE
        pins[match[1]] = match[2]
    sources = await reader.verified_indexed_sources(tuple(pins))
    facts = 0
    runs: set[str] = set()
    bodies: set[str] = set()
    evidence: set[str] = set()
    independent = True
    for key, digest in pins.items():
        context = _checked_source(sources.get(key), project, digest)
        if context is None:
            return _UNAVAILABLE
        if context.memory_function is MemoryFunction.FACTUAL:
            facts += 1
            continue
        if context.memory_function is not MemoryFunction.EXPERIENTIAL:
            independent = False
            continue
        provenance = provenance_metadata(context)
        run = provenance.source_run_id
        body = context.context_metadata.get("content_hash")
        if not run or not body:
            return _UNAVAILABLE
        inputs = set(provenance.evidence_refs)
        if run in runs or body in bodies or evidence.intersection(inputs):
            independent = False
            continue
        runs.add(run)
        bodies.add(body)
        evidence.update(inputs)
    ready = independent and facts >= 1 and len(runs) >= 2
    return ProcedureReview(
        ready_for_owner_review=ready,
        reasons=() if ready else ("evidence_requirements_not_met",),
        independent_runs=len(runs),
        factual_sources=facts,
    )


def _checked_source(
    note: ObsidianNote | None, project: str, digest: str
) -> ContextRecord | None:
    """Never expose which dependency is missing, withdrawn or private."""
    if (
        note is None
        or not digest
        or note.source_hash != digest
        or note.index_status is not ObsidianIndexStatus.INDEXED
        or note.alexandria_type is not AlexandriaNoteType.CONTEXT
        or not note.is_shared_source(project)
        or note.is_summary()
        or "_Ops" in note.relative_path.split("/")
    ):
        return None
    try:
        context = context_record_from_obsidian_note(note, verify_body_hash=False)
        if context.kind is not ContextKind.USAGE and context_is_current(context):
            return context
    except ValueError:
        return None
    return None
