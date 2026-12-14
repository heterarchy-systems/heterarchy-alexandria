"""Build Obsidian note index payloads from Markdown files."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from app.obsidian.application.graph.relations.native_obsidian_graph_edge_builder import (
    create_native_obsidian_graph_edge_builder,
)
from app.obsidian.application.notes.frontmatter.obsidian_context_frontmatter_mapper import (
    context_identity_from_frontmatter,
    normalized_context_frontmatter,
)
from app.obsidian.application.notes.frontmatter.obsidian_frontmatter_redaction import (
    frontmatter_contains_secret_field,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianNoteIndex
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.markdown.frontmatter import (
    FrontmatterValue,
    frontmatter_json,
    frontmatter_list,
    frontmatter_text,
)
from app.obsidian.infrastructure.markdown.native_note_index_compute import (
    create_native_note_index_compute_provider,
)


def note_index_from_path(
    path: Path,
    relative_path: str,
    alexandria_root: str,
    max_source_bytes: int | None = None,
) -> ObsidianNoteIndex | None:
    """Read one Markdown file and build an index payload when managed.

    Args:
        path: Absolute Markdown path.
        relative_path: Vault-relative Markdown path.
        alexandria_root: Managed Alexandria root, or "." when the vault is root.
        max_source_bytes: Optional source-byte ceiling for bounded reads.

    Returns:
        Index payload, or None when Alexandria frontmatter is missing.
    """
    return _note_payload_from_path(
        path,
        relative_path,
        alexandria_root=alexandria_root,
        max_source_bytes=max_source_bytes,
    )


def note_snapshot_payload_from_path(
    path: Path,
    relative_path: str,
    max_source_bytes: int | None = None,
) -> ObsidianNoteIndex | None:
    """Build a chunk-free index payload for bounded identity snapshots.

    Identity resolution, projection-integrity scans, and verified readbacks
    never read chunk or edge rows, so the dominant per-file allocation is
    skipped while analysis, title fallback, and hashing stay on the Rust
    authority. ``content_hash`` keeps its per-type semantics; ``source_hash``
    is the raw document hash used for byte-verified readbacks.

    Args:
        path: Absolute Markdown path.
        relative_path: Vault-relative Markdown path.
        max_source_bytes: Optional source-byte ceiling for bounded reads.

    Returns:
        Chunk-free index payload, or None when Alexandria frontmatter is missing.
    """
    return _note_payload_from_path(
        path,
        relative_path,
        alexandria_root=None,
        max_source_bytes=max_source_bytes,
    )


def _note_payload_from_path(
    path: Path,
    relative_path: str,
    *,
    alexandria_root: str | None,
    max_source_bytes: int | None,
) -> ObsidianNoteIndex | None:
    """Load and map one native source result for indexing or identity snapshots.

    Args:
        path: Absolute Markdown path.
        relative_path: Vault-relative Markdown path.
        alexandria_root: Managed root for full graph indexing, or None for snapshots.
        max_source_bytes: Optional source-byte ceiling for bounded reads.

    Returns:
        Normalized index payload, or None when Alexandria frontmatter is missing.
    """
    text = read_source_text(path, max_source_bytes=max_source_bytes)
    if frontmatter_contains_secret_field(text):
        raise ValueError(
            "FRONTMATTER_SECRET_DETECTED: frontmatter contains a secret-like field"
        )
    computed = create_native_note_index_compute_provider().compute(
        text,
        relative_path,
        include_chunks=(
            alexandria_root is not None
            and not _is_ops_path(relative_path, alexandria_root)
        ),
    )
    note_type = _note_type_from_frontmatter(computed.frontmatter)
    if note_type is None:
        return None
    note_id = frontmatter_text(computed.frontmatter, "id")
    if not note_id:
        raise ValueError("FRONTMATTER_PARSE_ERROR: managed note is missing id")
    stat = path.stat()
    body = computed.body
    frontmatter = frontmatter_json(computed.frontmatter)
    frontmatter["alexandria_type"] = note_type.value
    project = frontmatter_text(computed.frontmatter, "project")
    status = frontmatter_text(computed.frontmatter, "status") or "active"
    note_content_hash = computed.content_hash
    if note_type is AlexandriaNoteType.CONTEXT:
        identity = context_identity_from_frontmatter(
            frontmatter,
            project=project,
            status=status,
            generated_content_hash=computed.body_hash,
        )
        frontmatter.update(normalized_context_frontmatter(identity))
        frontmatter.pop("provenance", None)
        project = identity.project
        status = identity.status.value
        note_content_hash = identity.content_hash
    return ObsidianNoteIndex(
        note_id=note_id,
        relative_path=relative_path,
        alexandria_type=note_type,
        title=computed.title,
        status=status,
        tags=tuple(frontmatter_list(computed.frontmatter, "tags")),
        project=project,
        source=frontmatter_text(computed.frontmatter, "source"),
        content_hash=note_content_hash,
        source_hash=computed.content_hash,
        frontmatter=frontmatter,
        body=body,
        size_bytes=stat.st_size,
        modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
        chunks=computed.chunks,
        edges=(
            tuple(
                create_native_obsidian_graph_edge_builder().build(
                    note_id=note_id,
                    relative_path=relative_path,
                    alexandria_root=alexandria_root,
                    frontmatter=frontmatter,
                    body=body,
                )
            )
            if alexandria_root is not None
            else ()
        ),
    )


def read_source_text(path: Path, max_source_bytes: int | None) -> str:
    """Read complete UTF-8 source text with an optional byte ceiling.

    Args:
        path: Absolute Markdown source path.
        max_source_bytes: Optional maximum byte ceiling before failing closed.

    Returns:
        Decoded UTF-8 Markdown source text.
    """
    if max_source_bytes is None:
        return path.read_bytes().decode("utf-8")
    if max_source_bytes <= 0:
        raise ValueError("SOURCE_SCAN_LIMIT_EXCEEDED")
    with path.open("rb") as source:
        content = source.read(max_source_bytes + 1)
    if len(content) > max_source_bytes:
        raise ValueError("SOURCE_SCAN_LIMIT_EXCEEDED")
    return content.decode("utf-8")


def _is_ops_path(relative_path: str, alexandria_root: str | None) -> bool:
    """Return whether a vault-relative path lives inside operational ``_Ops/``.

    Args:
        relative_path: Vault-relative Markdown path.
        alexandria_root: Managed Alexandria root, or None for snapshots.

    Returns:
        True when the path resides under vault-root ``_Ops/`` or ``<alexandria_root>/_Ops/``.
    """
    normalized = relative_path.replace("\\", "/").strip("/")
    if normalized == "_Ops" or normalized.startswith("_Ops/"):
        return True
    if alexandria_root is None:
        return False
    root = alexandria_root.replace("\\", "/").strip("/")
    if not root or root == ".":
        return False
    ops_prefix = f"{root}/_Ops"
    return normalized == ops_prefix or normalized.startswith(f"{ops_prefix}/")


def _note_type_from_frontmatter(
    frontmatter: Mapping[str, FrontmatterValue],
) -> AlexandriaNoteType | None:
    """Extract and validate ``alexandria_type`` from parsed frontmatter.

    Args:
        frontmatter: Parsed frontmatter mapping.

    Returns:
        Validated Alexandria note type, or None when unmanaged.
    """
    explicit_value = frontmatter_text(frontmatter, "alexandria_type")
    if not explicit_value:
        return None
    try:
        return AlexandriaNoteType(explicit_value)
    except ValueError as exc:
        raise ValueError("FRONTMATTER_PARSE_ERROR: invalid alexandria_type") from exc
