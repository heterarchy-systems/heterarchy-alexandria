"""Typed evidence records serialized by recovery execution operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import NotRequired

from typing_extensions import TypedDict

from app.operations.application.recovery.execution.recovery_run_source_preservation import (
    SourcePreservationResultDict,
)
from app.shared.types.extra_types import JSONObject, JSONValue


class VaultReindexSummaryDict(TypedDict, closed=True):
    """Serialized summary from one vault reindex operation."""

    files_seen: int
    files_indexed: int
    files_skipped: int
    stale_marked: int
    errors: list[str]
    plan_fingerprint: str | None
    policy_version: str | None
    embedding_invalidated_documents: int
    diagnostic_count: int


@dataclass(frozen=True, slots=True)
class VaultReindexSummaryEvidence:
    """Immutable vault reindex summary used by recovery execution."""

    files_seen: int
    files_indexed: int
    files_skipped: int
    stale_marked: int
    errors: tuple[str, ...]
    plan_fingerprint: str | None
    policy_version: str | None
    embedding_invalidated_documents: int
    diagnostic_count: int

    def to_dict(self) -> VaultReindexSummaryDict:
        """Serialize the summary into its explicit wire mapping."""
        return VaultReindexSummaryDict(
            files_seen=self.files_seen,
            files_indexed=self.files_indexed,
            files_skipped=self.files_skipped,
            stale_marked=self.stale_marked,
            errors=list(self.errors),
            plan_fingerprint=self.plan_fingerprint,
            policy_version=self.policy_version,
            embedding_invalidated_documents=self.embedding_invalidated_documents,
            diagnostic_count=self.diagnostic_count,
        )


class RepairedErrorNoteDict(TypedDict, closed=True):
    """Serialized result for one successfully repaired note."""

    path: str
    note_id: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class RepairedErrorNoteEvidence:
    """Immutable identity evidence for one repaired note."""

    path: str
    note_id: str
    content_hash: str

    def to_dict(self) -> RepairedErrorNoteDict:
        """Serialize the repaired note into its explicit wire mapping."""
        return RepairedErrorNoteDict(
            path=self.path,
            note_id=self.note_id,
            content_hash=self.content_hash,
        )


class ManualRepairErrorNoteDict(TypedDict, closed=True):
    """Serialized diagnostic for one note requiring manual repair."""

    path: str
    error: str


@dataclass(frozen=True, slots=True)
class ManualRepairErrorNoteEvidence:
    """Immutable diagnostic for one note requiring manual repair."""

    path: str
    error: str

    def to_dict(self) -> ManualRepairErrorNoteDict:
        """Serialize the manual-repair diagnostic into its wire mapping."""
        return ManualRepairErrorNoteDict(path=self.path, error=self.error)


class RepairErrorNotesResultDict(TypedDict, closed=True):
    """Serialized aggregate from independent note repair attempts."""

    repaired: list[dict[str, JSONValue]]
    requires_manual_repair: list[dict[str, JSONValue]]


@dataclass(frozen=True, slots=True)
class RepairErrorNotesEvidence:
    """Immutable ordered results from independent note repair attempts."""

    repaired: tuple[RepairedErrorNoteEvidence, ...]
    requires_manual_repair: tuple[ManualRepairErrorNoteEvidence, ...]

    def to_dict(self) -> RepairErrorNotesResultDict:
        """Serialize repaired and manual-repair evidence in input order."""
        return RepairErrorNotesResultDict(
            repaired=[dict[str, JSONValue](**note.to_dict()) for note in self.repaired],
            requires_manual_repair=[
                dict[str, JSONValue](**note.to_dict())
                for note in self.requires_manual_repair
            ],
        )


class EmbeddingReindexSummaryDict(TypedDict, closed=True):
    """Serialized metrics from one context embedding reindex operation."""

    scanned: int
    updated: int
    skipped: int
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class EmbeddingReindexSummaryEvidence:
    """Immutable metrics from one context embedding reindex operation."""

    scanned: int
    updated: int
    skipped: int
    warnings: tuple[str, ...]

    def to_dict(self) -> EmbeddingReindexSummaryDict:
        """Serialize embedding metrics into their explicit wire mapping."""
        return EmbeddingReindexSummaryDict(
            scanned=self.scanned,
            updated=self.updated,
            skipped=self.skipped,
            warnings=list(self.warnings),
        )


class RepresentativeReadbackNoteDict(TypedDict, closed=True):
    """Serialized canonical identity and content digest for a read-back note."""

    id: str
    path: str
    title: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class RepresentativeReadbackNoteEvidence:
    """Immutable canonical identity and digest for a read-back note."""

    id: str
    path: str
    title: str
    content_hash: str

    def to_dict(self) -> RepresentativeReadbackNoteDict:
        """Serialize note identity evidence into its explicit wire mapping."""
        return RepresentativeReadbackNoteDict(
            id=self.id,
            path=self.path,
            title=self.title,
            content_hash=self.content_hash,
        )


class RepresentativeSearchMatchDict(TypedDict, closed=True):
    """Serialized search-hit identity shown in representative evidence."""

    id: str
    path: str
    title: str


@dataclass(frozen=True, slots=True)
class RepresentativeSearchMatchEvidence:
    """Immutable identity fields for one representative search hit."""

    id: str
    path: str
    title: str

    def to_dict(self) -> RepresentativeSearchMatchDict:
        """Serialize the search hit into its explicit wire mapping."""
        return RepresentativeSearchMatchDict(
            id=self.id,
            path=self.path,
            title=self.title,
        )


class RepresentativeSearchReadbackDict(TypedDict, closed=True):
    """Serialized id-based and path-based canonical read-back evidence."""

    id_read: RepresentativeReadbackNoteDict
    path_read: RepresentativeReadbackNoteDict


class RepresentativeSearchFailureDict(TypedDict, closed=True):
    """Serialized failure to locate or read the representative source."""

    matched: bool
    matches: list[RepresentativeSearchMatchDict]
    error: str


@dataclass(frozen=True, slots=True)
class RepresentativeSearchFailureEvidence:
    """Immutable failure outcome for representative source verification."""

    error: str
    matched: bool = False

    def to_dict(self) -> RepresentativeSearchFailureDict:
        """Serialize the failure using the stable failure wire shape."""
        return RepresentativeSearchFailureDict(
            matched=self.matched,
            matches=[],
            error=self.error,
        )


class RepresentativeSearchSuccessDict(TypedDict, closed=True):
    """Serialized successful representative search and identity read-back."""

    query: str
    expected_id: str
    expected_path: str
    matched: bool
    matches: list[RepresentativeSearchMatchDict]
    readback: RepresentativeSearchReadbackDict


@dataclass(frozen=True, slots=True)
class RepresentativeSearchSuccessEvidence:
    """Immutable successful representative search evidence."""

    query: str
    expected_id: str
    expected_path: str
    matched: bool
    matches: tuple[RepresentativeSearchMatchEvidence, ...]
    id_read: RepresentativeReadbackNoteEvidence
    path_read: RepresentativeReadbackNoteEvidence

    def to_dict(self) -> RepresentativeSearchSuccessDict:
        """Serialize search hits and both read-back identities."""
        return RepresentativeSearchSuccessDict(
            query=self.query,
            expected_id=self.expected_id,
            expected_path=self.expected_path,
            matched=self.matched,
            matches=[match.to_dict() for match in self.matches],
            readback=RepresentativeSearchReadbackDict(
                id_read=self.id_read.to_dict(),
                path_read=self.path_read.to_dict(),
            ),
        )


type RepresentativeSearchEvidence = (
    RepresentativeSearchFailureEvidence | RepresentativeSearchSuccessEvidence
)


class CurrentCompactUnavailableDict(TypedDict, closed=True):
    """Serialized failure to obtain optional CURRENT compact evidence."""

    available: bool
    error: str


@dataclass(frozen=True, slots=True)
class CurrentCompactUnavailableEvidence:
    """Immutable failure metadata for the optional compact readiness probe."""

    error: str

    def to_dict(self) -> CurrentCompactUnavailableDict:
        """Serialize the compact probe failure using its stable shape."""
        return CurrentCompactUnavailableDict(available=False, error=self.error)


class RecoveryRunVerificationResultDict(TypedDict, closed=True):
    """Serialized readiness, source preservation and retrieval evidence."""

    status: str
    ready: bool
    warnings: list[str]
    blockers: list[str]
    source_preservation: JSONObject
    representative_search: JSONObject
    current_compact: NotRequired[JSONValue]


@dataclass(frozen=True, slots=True)
class RecoveryRunVerificationEvidence:
    """Immutable aggregate of recovery readiness and source evidence."""

    status: str
    ready: bool
    warnings: tuple[str, ...]
    blockers: tuple[str, ...]
    source_preservation: SourcePreservationResultDict
    representative_search: RepresentativeSearchEvidence
    current_compact_included: bool
    current_compact: JSONValue

    def to_dict(self) -> RecoveryRunVerificationResultDict:
        """Serialize readiness while preserving optional compact-key presence."""
        if self.current_compact_included:
            return RecoveryRunVerificationResultDict(
                status=self.status,
                ready=self.ready,
                warnings=list(self.warnings),
                blockers=list(self.blockers),
                source_preservation=dict[str, JSONValue](**self.source_preservation),
                representative_search=dict[str, JSONValue](
                    **self.representative_search.to_dict()
                ),
                current_compact=self.current_compact,
            )
        return RecoveryRunVerificationResultDict(
            status=self.status,
            ready=self.ready,
            warnings=list(self.warnings),
            blockers=list(self.blockers),
            source_preservation=dict[str, JSONValue](**self.source_preservation),
            representative_search=dict[str, JSONValue](
                **self.representative_search.to_dict()
            ),
        )
