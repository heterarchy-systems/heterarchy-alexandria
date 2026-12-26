"""Map parsed vault notes and prior state to canonical native compile inputs."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial

from app.obsidian.application.notes.lifecycle.obsidian_context_reindex_manifest import (
    ContextReindexCandidate,
)
from app.obsidian.domain.contracts.obsidian_contracts import context_publication
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.domain.repositories.index import (
    ObsidianIncrementalDocumentState,
)
from app.obsidian.infrastructure.markdown.paths import canonical_relative_path
from app.shared.infrastructure.native_compute.native_compile_plan import (
    CompileContextIdentityWire,
    CompileDocumentWire,
    CompileEdgeWire,
    CompileManifestCandidateWire,
    CompilePolicyWire,
    PreviousCompilationSnapshotWire,
    PreviousDocumentStateWire,
)
from app.shared.search.markdown_text_chunking import (
    DEFAULT_SEARCH_CHUNK_MAX_CHARS,
    DEFAULT_SEARCH_CHUNK_OVERLAP_CHARS,
)
from app.shared.types.extra_types import JSONObject


class VaultCompileInputMapper:
    """Build the typed inputs consumed by the Rust compile-plan authority."""

    @staticmethod
    def aliases(frontmatter: JSONObject) -> tuple[str, ...]:
        """Decode the alias list consumed by graph link-name resolution."""
        aliases = frontmatter.get("aliases")
        if isinstance(aliases, str):
            return (aliases,) if aliases.strip() else ()
        if isinstance(aliases, list):
            return tuple(
                alias for alias in aliases if isinstance(alias, str) and alias.strip()
            )
        return ()

    @classmethod
    def document(cls, candidate: ContextReindexCandidate) -> CompileDocumentWire:
        """Build one strict compile input from a parsed note payload."""
        payload = candidate.payload
        return CompileDocumentWire(
            relative_path=payload.relative_path,
            note_id=payload.note_id,
            title=payload.title,
            alexandria_type=payload.alexandria_type.value,
            status=payload.status,
            aliases=list(cls.aliases(payload.frontmatter)),
            source_hash=payload.source_hash or "",
            chunk_hashes=[chunk.content_hash for chunk in payload.chunks],
            edges=[
                CompileEdgeWire(
                    edge_id=edge.edge_id,
                    target_note_id=edge.target_note_id,
                    target_path=edge.target_path,
                )
                for edge in payload.edges
            ],
            manifest_candidate=_manifest_candidate(
                note_id=payload.note_id,
                relative_path=payload.relative_path,
                is_context=payload.alexandria_type is AlexandriaNoteType.CONTEXT,
                frontmatter=payload.frontmatter,
            ),
        )

    @classmethod
    def unchanged_document(
        cls,
        state: ObsidianIncrementalDocumentState,
        *,
        include_details: bool,
    ) -> CompileDocumentWire:
        """Build one compile input from persisted metadata for an unchanged note."""
        frontmatter = state.frontmatter
        return CompileDocumentWire(
            relative_path=state.relative_path,
            note_id=state.note_id,
            title=state.title,
            alexandria_type=state.alexandria_type,
            status=state.status,
            aliases=list(cls.aliases(frontmatter)),
            source_hash=state.source_hash,
            chunk_hashes=list(state.chunk_hashes) if include_details else [],
            edges=[
                CompileEdgeWire(
                    edge_id=edge.edge_id,
                    target_note_id=edge.target_note_id,
                    target_path=edge.target_path,
                )
                for edge in (state.edges if include_details else ())
            ],
            manifest_candidate=_manifest_candidate(
                note_id=state.note_id,
                relative_path=state.relative_path,
                is_context=state.alexandria_type == AlexandriaNoteType.CONTEXT.value,
                frontmatter=frontmatter,
            ),
        )

    @staticmethod
    def policy(embedding_fingerprint_key: str) -> CompilePolicyWire:
        """Construct the current vault compile policy.

        Args:
            embedding_fingerprint_key: Active embedding identity or disabled marker.
        """
        return CompilePolicyWire(
            chunk_max_chars=DEFAULT_SEARCH_CHUNK_MAX_CHARS,
            chunk_overlap_chars=DEFAULT_SEARCH_CHUNK_OVERLAP_CHARS,
            embedding_fingerprint_key=embedding_fingerprint_key,
        )

    @staticmethod
    def previous_snapshot(
        states: Sequence[ObsidianIncrementalDocumentState],
        embedding_fingerprint_key: str,
    ) -> PreviousCompilationSnapshotWire:
        """Construct the previous-state snapshot for native compilation."""
        return PreviousCompilationSnapshotWire(
            embedding_fingerprint_key=embedding_fingerprint_key,
            documents=[
                PreviousDocumentStateWire(
                    note_id=state.note_id,
                    relative_path=state.relative_path,
                    source_hash=state.source_hash,
                    chunk_hashes=list(state.chunk_hashes),
                    edge_ids=list(state.edge_ids),
                )
                for state in states
            ],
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
