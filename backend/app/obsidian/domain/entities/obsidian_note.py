"""Read models for Obsidian-backed Alexandria notes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.obsidian.domain.contracts.obsidian_contracts import ObsidianNoteIndex
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianIdentityResolution,
    ObsidianIndexErrorCode,
    ObsidianIndexStatus,
    ObsidianRelationType,
    ObsidianWriteMatchBy,
    ObsidianWriteMode,
    ObsidianWriteOperation,
)
from app.shared.types.extra_types import JSONObject


@dataclass(slots=True, kw_only=True)
class ObsidianNote:
    """Indexed Alexandria-managed Markdown note."""

    note_id: str
    relative_path: str
    alexandria_type: AlexandriaNoteType
    title: str
    status: str
    tags: tuple[str, ...]
    project: str | None
    source: str | None
    content_hash: str
    frontmatter: JSONObject
    body: str
    index_status: ObsidianIndexStatus
    error_message: str | None
    size_bytes: int
    modified_at: datetime
    indexed_at: datetime | None
    source_hash: str | None
    revision_seen_at: datetime | None = None

    def __post_init__(self) -> None:
        """Normalize note tags to an immutable sequence."""
        self.tags = tuple(self.tags)

    def is_shared_source(self, project: str | None) -> bool:
        """Check a canonical source before reuse by a project-level operation."""
        return (
            self.has_shared_owner(project)
            and self.status.casefold() in ("active", "current")
            and not self.frontmatter.get("superseded_by_context_id")
        )

    def is_summary(self) -> bool:
        """Derived compacts cannot stand in for independent primary evidence."""
        doc_type = self.frontmatter.get("document_type")
        return (
            self.alexandria_type is AlexandriaNoteType.MEMORY_COMPACT
            or self.frontmatter.get("context_kind") == "COMPACT"
            or bool(self.frontmatter.get("compact_granularity"))
            or (
                isinstance(doc_type, str)
                and doc_type.casefold().endswith("-temporal-compact")
            )
        )

    def retains_history(self) -> bool:
        """Only explicitly dated shared Context editions can be retained."""
        return (
            self.alexandria_type is AlexandriaNoteType.CONTEXT
            and self.index_status is ObsidianIndexStatus.INDEXED
            and self.status.casefold() in ("active", "current", "superseded")
            and self.has_shared_owner(self.project)
            and bool(self.source_hash)
            and self.indexed_at is not None
            and self.frontmatter.get("available_at") is not None
            and self.frontmatter.get("context_kind") != "USAGE"
            and not self.is_summary()
            and "_Ops" not in self.relative_path.split("/")
        )

    def has_shared_owner(self, project: str | None) -> bool:
        """Check ownership independently of lifecycle for authorized review."""
        fields = self.frontmatter
        if (
            self.project != project
            or fields.get("project", project) != project
            or any(
                fields.get(key) is not None
                for key in ("workspace_id", "agent_id", "user_id", "session_id")
            )
        ):
            return False
        expected = "GLOBAL" if project is None else "PROJECT"
        scope = fields.get("scope", expected)
        visibility = fields.get("visibility", scope)
        return (
            isinstance(scope, str)
            and scope.strip().upper() == expected
            and isinstance(visibility, str)
            and visibility.strip().upper() in ("GLOBAL", expected)
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVaultSourceSnapshot:
    """Bounded source-owned Markdown snapshot for exact identity resolution."""

    notes: tuple[ObsidianNoteIndex, ...]
    complete: bool
    scanned_paths: int
    errors: tuple[str, ...] = field(default_factory=tuple)
    entries_seen: int = 0
    total_bytes: int = 0

    def __post_init__(self) -> None:
        """Normalize snapshot collections to immutable sequences."""
        object.__setattr__(self, "notes", tuple(self.notes))
        object.__setattr__(self, "errors", tuple(self.errors))


@dataclass(slots=True, kw_only=True)
class ObsidianNoteWriteResult:
    """Structured outcome and pipeline visibility for an explicit note write."""

    operation: ObsidianWriteOperation
    write_mode: ObsidianWriteMode
    match_by: ObsidianWriteMatchBy
    note: ObsidianNote
    storage_status: str
    metadata_status: str
    fts_status: str
    graph_edge_index_status: str
    graph_projection_status: str
    reindex_required: bool
    warnings: tuple[str, ...] = field(default_factory=tuple)
    source_hash: str | None

    def __post_init__(self) -> None:
        """Normalize warnings to an immutable sequence."""
        self.warnings = tuple(self.warnings)


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianNoteRawRead:
    """Raw malformed-note read result for operator repair inspection."""

    relative_path: str
    raw_text: str | None
    content_hash: str | None
    byte_length: int | None
    parse_status: str
    parse_error: str | None
    frontmatter: JSONObject | None
    body: str | None
    note_id: str | None
    index_status: str | None
    byte_exact: bool = True
    """Whether raw_text is the exact durable source bytes."""


@dataclass(slots=True, kw_only=True)
class ObsidianFrontmatterRepairResult:
    """Truthful evidence for one byte-preserving frontmatter repair."""

    content_hash_before: str
    content_hash_after: str
    body_hash_before: str
    body_hash_after: str
    body_byte_exact_preserved: bool
    removed_server_owned_fields: tuple[str, ...]
    parse_status: str
    index_status: str
    note_id: str
    relative_path: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianCanonicalIdentityResult:
    """Generic frontmatter-backed canonical report identity resolution."""

    canonical_report_family: str
    canonical_entity: str
    canonical_path: str
    existing_note_id: str | None
    aliases: tuple[str, ...]
    resolution: ObsidianIdentityResolution
    candidate_paths: tuple[str, ...] = field(default_factory=tuple)
    source_payload: ObsidianNoteIndex | None

    def __post_init__(self) -> None:
        """Normalize resolver collections to immutable sequences."""
        object.__setattr__(self, "aliases", tuple(self.aliases))
        object.__setattr__(self, "candidate_paths", tuple(self.candidate_paths))


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianRelatedNote:
    """Related note result ranked by graph edge evidence."""

    note: ObsidianNote
    relation: ObsidianRelationType
    source_kind: ObsidianEdgeSourceKind
    direction: str
    score: float
    edge_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianSearchHit:
    """One Obsidian search result with path and snippet metadata."""

    note: ObsidianNote
    excerpt: str
    score: float
    chunk_id: str | None
    heading_path: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianReindexResult:
    """Summary of one vault indexing pass."""

    files_seen: int
    files_indexed: int
    files_skipped: int
    stale_marked: int
    errors: tuple[str, ...] = field(default_factory=tuple)
    error_details: tuple[ObsidianIndexError, ...] = field(default_factory=tuple)
    skip_reasons: dict[str, int] = field(default_factory=dict)
    edge_targets_resolved: int = 0
    plan_fingerprint: str | None
    policy_version: str | None
    embedding_invalidated_documents: int = 0
    diagnostic_count: int = 0

    def __post_init__(self) -> None:
        """Normalize reindex diagnostics to immutable sequences."""
        object.__setattr__(self, "errors", tuple(self.errors))
        object.__setattr__(self, "error_details", tuple(self.error_details))
        object.__setattr__(self, "skip_reasons", dict(self.skip_reasons))


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianIndexError:
    """Structured failure recorded for one note during reindex."""

    note_path: str
    context_id: str | None
    error_code: ObsidianIndexErrorCode
    error_message: str
    detected_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVaultStatus:
    """Local Obsidian integration status."""

    vault_path: str
    alexandria_root: str
    vault_exists: bool
    alexandria_root_exists: bool
    indexed_notes: int
    stale_notes: int
    error_notes: int
    index_errors: tuple[ObsidianIndexError, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        """Normalize index errors to an immutable sequence."""
        object.__setattr__(self, "index_errors", tuple(self.index_errors))


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVaultLocation:
    """Canonical Vault location without opening the rebuildable index."""

    vault_path: str
    alexandria_root: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVaultMoveCandidate:
    """One planned vault move after safety validation."""

    source_path: str
    destination_path: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVaultMoveSkip:
    """One skipped vault move with the safety reason."""

    source_path: str
    destination_path: str
    reason: str


@dataclass(slots=True, kw_only=True)
class ObsidianVaultMovePlan:
    """Dry-run plan for a safe vault move operation."""

    status: str
    hard_delete_performed: bool
    moves: tuple[ObsidianVaultMoveCandidate, ...]
    skipped: tuple[ObsidianVaultMoveSkip, ...]
    ambiguous: tuple[ObsidianVaultMoveSkip, ...]

    def __post_init__(self) -> None:
        """Normalize planned move groups to immutable sequences."""
        self.moves = tuple(self.moves)
        self.skipped = tuple(self.skipped)
        self.ambiguous = tuple(self.ambiguous)


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVaultMoveApplied:
    """One move that was safely applied."""

    source_path: str
    destination_path: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVaultMoveVerification:
    """Verification summary after applying a vault move plan."""

    source_root_loose_notes_remaining: int
    reindex_status: str
    verification_hits: int


@dataclass(slots=True, kw_only=True)
class ObsidianVaultMoveReport:
    """Final report for a safe vault move operation."""

    status: str
    hard_delete_performed: bool
    moved: tuple[ObsidianVaultMoveApplied, ...]
    skipped: tuple[ObsidianVaultMoveSkip, ...]
    ambiguous: tuple[ObsidianVaultMoveSkip, ...]
    verification: ObsidianVaultMoveVerification
    report_markdown_path: str
    report_json_path: str

    def __post_init__(self) -> None:
        """Normalize applied move groups to immutable sequences."""
        self.moved = tuple(self.moved)
        self.skipped = tuple(self.skipped)
        self.ambiguous = tuple(self.ambiguous)
