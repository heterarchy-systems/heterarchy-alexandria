"""Map parsed vault notes and prior state to canonical native compile inputs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import partial

from app.obsidian.application.vault.vault_reindex_scanner import VaultScanOutcome
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianNoteIndex,
    context_publication,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.domain.repositories.index import (
    ObsidianCompilationDetails,
    ObsidianIncrementalDocumentState,
)
from app.obsidian.infrastructure.markdown.paths import canonical_relative_path
from app.shared.infrastructure.native_compute.native_compile_plan import (
    CompileContextIdentityWire,
    CompileDocumentWire,
    CompileEdgeWire,
    CompileManifestCandidateWire,
    CompilePlanResult,
    CompilePolicyWire,
    PreviousCompilationSnapshotWire,
    PreviousDocumentStateWire,
    create_native_compile_plan_provider,
)
from app.shared.search.markdown_text_chunking import (
    DEFAULT_SEARCH_CHUNK_MAX_CHARS,
    DEFAULT_SEARCH_CHUNK_OVERLAP_CHARS,
)
from app.shared.types.extra_types import JSONObject


class VaultCompileInputMapper:
    """Build the typed inputs consumed by the Rust compile-plan authority."""

    @staticmethod
    def aliases(frontmatter: JSONObject) -> list[str]:
        """Decode the alias list consumed by graph link-name resolution."""
        aliases = frontmatter.get("aliases")
        if isinstance(aliases, str):
            return [aliases] if aliases.strip() else []
        if isinstance(aliases, list):
            return [
                alias for alias in aliases if isinstance(alias, str) and alias.strip()
            ]
        return []

    @classmethod
    def document(
        cls, note: ObsidianNoteIndex | ObsidianIncrementalDocumentState
    ) -> CompileDocumentWire:
        """Only reparsed documents carry chunks and outgoing links."""
        parsed = note if isinstance(note, ObsidianNoteIndex) else None
        return CompileDocumentWire(
            relative_path=note.relative_path,
            note_id=note.note_id,
            title=note.title,
            aliases=cls.aliases(note.frontmatter),
            source_hash=note.source_hash or "",
            chunk_hashes=[chunk.content_hash for chunk in parsed.chunks]
            if parsed
            else [],
            edges=[
                CompileEdgeWire(
                    edge_id=edge.edge_id,
                    target_note_id=edge.target_note_id,
                    target_path=edge.target_path,
                )
                for edge in (parsed.edges if parsed else ())
            ],
            manifest_candidate=_manifest_candidate(
                note_id=note.note_id,
                relative_path=note.relative_path,
                is_context=note.alexandria_type == AlexandriaNoteType.CONTEXT,
                frontmatter=note.frontmatter,
            ),
        )

    @classmethod
    def compile(
        cls,
        scan: VaultScanOutcome,
        states: Sequence[ObsidianIncrementalDocumentState],
        details: Mapping[str, ObsidianCompilationDetails],
        current_key: str,
        previous_key: str,
    ) -> CompilePlanResult:
        """Build and consume the wire in one off-loop call, keeping SQL on its owner."""
        documents = [cls.document(candidate) for candidate in scan.parsed_candidates]
        documents.extend(cls.document(state) for state in scan.unchanged_states)
        previous: list[PreviousDocumentStateWire] = []
        for state in states:
            prior = details.get(state.note_id)
            previous.append(
                PreviousDocumentStateWire(
                    note_id=state.note_id,
                    relative_path=state.relative_path,
                    source_hash=state.source_hash,
                    chunk_hashes=list(prior.chunk_hashes) if prior else None,
                    edge_ids=list(prior.edge_ids) if prior else [],
                )
            )
        return create_native_compile_plan_provider().compile(
            policy=CompilePolicyWire(
                chunk_max_chars=DEFAULT_SEARCH_CHUNK_MAX_CHARS,
                chunk_overlap_chars=DEFAULT_SEARCH_CHUNK_OVERLAP_CHARS,
                embedding_fingerprint_key=current_key,
            ),
            current_documents=documents,
            previous=PreviousCompilationSnapshotWire(
                embedding_fingerprint_key=previous_key, documents=previous
            ),
        )


def _manifest_candidate(
    note_id: str,
    relative_path: str,
    is_context: bool,
    frontmatter: JSONObject,
) -> CompileManifestCandidateWire:
    """Build the identity and supersession facts used for manifest acceptance."""
    text = partial(_frontmatter_text, frontmatter)
    return CompileManifestCandidateWire(
        note_id=note_id,
        relative_path=relative_path,
        canonical_relative_path=canonical_relative_path(relative_path),
        is_context=is_context,
        identity=CompileContextIdentityWire(
            scope=text("scope"),
            project=text("project"),
            workspace_id=text("workspace_id"),
            agent_id=text("agent_id"),
            user_id=text("user_id"),
            session_id=text("session_id"),
            content_hash=text("content_hash"),
            visibility=text("visibility") or text("scope"),
            publication=context_publication(frontmatter),
        ),
        supersedes_context_id=text("supersedes_context_id"),
        superseded_by_context_id=text("superseded_by_context_id"),
    )


def _frontmatter_text(frontmatter: JSONObject, key: str) -> str | None:
    """Return one string-only frontmatter value for manifest reconstruction.

    Returns:
        String field value when present with string type, otherwise None.
    """
    value = frontmatter.get(key)
    return value if isinstance(value, str) else None
