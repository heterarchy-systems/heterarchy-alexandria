"""Pure policy helpers for bounded high-level recall."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from heapq import nlargest

from app.memory.application.retrieval.context_retrieval_metadata import (
    provenance_metadata,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    cached_scope_identity,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ScopeIdentity,
    project_less_scope_boundary,
)
from app.memory.domain.contracts.recall_contracts import (
    RecallNoteIdSelector,
    RecallPathSelector,
    RecallRequest,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.entities.recall import RecallMatch
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.recall_enums import (
    RecallProjectAffinity,
    RecallRoute,
    RecallScopeMode,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.types.extra_types import JSONValue

MAX_RELATED_PROJECTS = 4
FTS_GATE_THRESHOLD = 0.14
VECTOR_GATE_THRESHOLD = 0.9490
# shortcut: 0.002 is an initial ambiguity gap, calibrate from labeled retrieval outcomes.
VECTOR_AMBIGUITY_GAP = 0.002


_AFFINITY_ORDER = {
    RecallProjectAffinity.PRIMARY: 0,
    RecallProjectAffinity.RELATED: 1,
    RecallProjectAffinity.GLOBAL: 2,
}

FALLBACK_ROUTES = frozenset(
    {
        RecallRoute.RELATED_PROJECT_FTS,
        RecallRoute.RELATED_PROJECT_SEMANTIC,
        RecallRoute.GLOBAL_FTS,
        RecallRoute.GLOBAL_SEMANTIC,
    }
)


def _is_exact_match(item: RecallMatch) -> bool:
    """Return whether the match came from an explicit source selector."""
    provenance = item.provenance
    return provenance.route is RecallRoute.EXACT_SELECTOR or (
        provenance.exact_contribution is not None
    )


def _is_summary_match(item: RecallMatch) -> bool:
    """Return whether only a derived or compact representation was retrieved."""
    metadata = item.match.context.context_metadata
    return (
        item.match.context.kind is ContextKind.COMPACT
        or item.provenance.authority == "DERIVED"
        or metadata.get("compact_granularity") is not None
    )


def _lexical_evidence(match: ContextSearchMatch) -> bool:
    return (
        not match.partial_fts
        and match.fts_score is not None
        and match.fts_score >= FTS_GATE_THRESHOLD
    )


def _is_gate_confident(item: RecallMatch) -> bool:
    """Return whether one original-source match clears the calibrated gate."""
    provenance = item.provenance
    if _is_exact_match(item):
        return True
    if _is_summary_match(item):
        return False
    if item.match.title_match:
        return item.match.score == 1.0
    if _lexical_evidence(item.match):
        return True
    return (
        provenance.vector_score is not None
        and provenance.vector_score >= VECTOR_GATE_THRESHOLD
    )


@dataclass(frozen=True, slots=True)
class RecallConfidence:
    """Whether returned evidence clears the gate, with a safe reason to abstain."""

    matched: bool
    warning: str | None = None


def _ambiguity(originals: Sequence[RecallMatch]) -> str | None:
    """Keep distinct editions visible even when both cite the same source."""
    publications: dict[tuple[str, str, str, str, str], set[tuple[str | None, str]]] = {}
    vector_scores: dict[tuple[str, ...], float] = {}
    lexical = False
    seen: set[tuple[str, str]] = set()
    for item in originals:
        match = item.match
        provenance = item.provenance
        text = RecallMatchPolicy.metadata_text
        family, entity = text(match, "report_family"), text(match, "entity")
        day, week = text(match, "date"), text(match, "week")
        digest = text(match, "content_hash") or provenance.source_revision
        if provenance.project and family and entity and (day or week) and digest:
            key = (provenance.project, family, entity, day or "", week or "")
            versions = publications.setdefault(key, set())
            edition = text(match, "edition")
            if any(e != edition and d != digest for e, d in versions):
                return "Multiple source editions contain differing content. Specify the original edition."
            versions.add((edition, digest))
        if _lexical_evidence(match):
            lexical = True
        if lexical or match.vector_score is None:
            continue
        identity = (
            ("body", digest) if digest else ("note", provenance.canonical_context_id)
        )
        if identity in seen:
            continue
        seen.add(identity)
        refs = provenance_metadata(match.context).evidence_refs
        source = ("refs", *sorted(set(refs))) if refs else identity
        vector_scores[source] = max(match.vector_score, vector_scores.get(source, 0.0))

    if not lexical and len(vector_scores) > 1:
        first, second = nlargest(2, vector_scores.values())
        if first >= VECTOR_GATE_THRESHOLD and first - second < VECTOR_AMBIGUITY_GAP:
            return "Close-scoring semantic candidates require an explicit source identifier."
    return None


def _is_fallback_match(item: RecallMatch) -> bool:
    """Return whether one recall match came from a non-primary fallback stage."""
    provenance = item.provenance
    return provenance.route in FALLBACK_ROUTES or (
        provenance.route is RecallRoute.TEMPORAL_HISTORICAL
        and provenance.project_affinity is not RecallProjectAffinity.PRIMARY
    )


class RecallScopePolicy:
    """Validate recall requests and derive scope routing identities."""

    @staticmethod
    def validated_request(request: RecallRequest) -> RecallRequest:
        """Validate internal limits and normalize identity strings once.

        Raises:
            MemoryContextValidationError: If query, limit, or related project bounds are invalid.
        """
        query = request.query.strip()
        if not query:
            raise MemoryContextValidationError("recall query is required")
        if request.limit < 1 or request.limit > 50:
            raise MemoryContextValidationError("recall limit must be between 1 and 50")
        related = tuple(
            dict.fromkeys(
                item.strip() for item in request.related_projects if item.strip()
            )
        )
        if len(related) > MAX_RELATED_PROJECTS:
            raise MemoryContextValidationError(
                "related_projects must contain at most 4 projects"
            )
        if request.exact_only and request.selector is None:
            raise MemoryContextValidationError("exact_only requires exact_selector")
        if request.known_at is not None:
            if request.kind in (ContextKind.COMPACT, ContextKind.USAGE):
                raise MemoryContextValidationError(
                    "known_at requires dated Context evidence, not compacts or skills"
                )
            if request.as_of is None or request.known_at.utcoffset() is None:
                raise MemoryContextValidationError(
                    "known_at requires as_of and a timezone"
                )
            if request.selector is not None and not request.exact_only:
                raise MemoryContextValidationError(
                    "Historical selectors require exact_only with known_at"
                )
        elif request.exact_only and request.as_of is not None:
            raise MemoryContextValidationError(
                "Historical exact lookup requires known_at"
            )
        if request.as_of is not None and request.strategy is RagStrategy.AUTO:
            raise MemoryContextValidationError(
                "Graph expansion cannot verify historical evidence"
            )
        return replace(
            request,
            query=query,
            include_scopes=tuple(dict.fromkeys(request.include_scopes)),
            project=_normalize_identity(request.project),
            workspace_id=_normalize_identity(request.workspace_id),
            agent_id=_normalize_identity(request.agent_id),
            session_id=_normalize_identity(request.session_id),
            user_id=_normalize_identity(request.user_id),
            related_projects=related,
            include_lifecycle_statuses=tuple(
                dict.fromkeys(request.include_lifecycle_statuses)
            ),
        )

    @staticmethod
    def resolve_scope_identity(
        request: RecallRequest,
    ) -> tuple[ScopeIdentity, tuple[ContextScope, ...], tuple[str, ...]]:
        """Resolve AUTO lanes or validate STRICT lanes through existing authority.

        Raises:
            MemoryContextValidationError: If required scope identity fields are missing in STRICT mode.
        """
        if request.scope_mode is RecallScopeMode.STRICT:
            scopes = request.include_scopes or (ContextScope.GLOBAL,)
            try:
                identity = cached_scope_identity(
                    scopes,
                    request.project,
                    request.workspace_id,
                    request.agent_id,
                    request.user_id,
                    request.session_id,
                )
            except ValueError as exc:
                raise MemoryContextValidationError(str(exc)) from exc
            return identity, scopes, ()

        requested = request.include_scopes or (
            ContextScope.PROJECT,
            ContextScope.AGENT,
            ContextScope.SESSION,
            ContextScope.USER,
            ContextScope.GLOBAL,
        )
        # A missing project is not skipped: project-less PROJECT means every project.
        identities = {
            ContextScope.AGENT: request.agent_id,
            ContextScope.SESSION: request.session_id,
            ContextScope.USER: request.user_id,
        }
        available: list[ContextScope] = []
        skipped: list[str] = []
        for scope in requested:
            identity = identities.get(scope)
            if scope in (ContextScope.GLOBAL, ContextScope.PROJECT) or (
                identity is not None
            ):
                if scope not in available:
                    available.append(scope)
                continue
            skipped.append(f"{scope.value}:identity_unavailable")
        if not available:
            raise MemoryContextValidationError(
                ", ".join(f"MISSING_{scope.value}_ID" for scope in requested)
            )
        try:
            identity = project_less_scope_boundary(
                available,
                request.project,
                lambda scopes: cached_scope_identity(
                    scopes,
                    request.project,
                    request.workspace_id,
                    request.agent_id,
                    request.user_id,
                    request.session_id,
                ),
            )
        except ValueError as exc:
            raise MemoryContextValidationError(str(exc)) from exc
        if request.workspace_id is None:
            skipped.append("WORKSPACE:identity_unavailable")
        return identity, tuple(available), tuple(skipped)

    @staticmethod
    def historical_lifecycle_statuses(
        request: RecallRequest,
    ) -> tuple[ContextRecallLifecycleStatus, ...]:
        """Include stored lifecycle rows needed for as-of temporal filtering."""
        if request.include_lifecycle_statuses:
            return request.include_lifecycle_statuses
        return (
            ContextRecallLifecycleStatus.CURRENT,
            ContextRecallLifecycleStatus.ACTIVE,
            ContextRecallLifecycleStatus.SAVED,
            ContextRecallLifecycleStatus.SAVED_WITH_WARNINGS,
            ContextRecallLifecycleStatus.REDACTED_AND_SAVED,
            ContextRecallLifecycleStatus.REVIEWED,
            ContextRecallLifecycleStatus.SUPERSEDED,
            ContextRecallLifecycleStatus.ARCHIVED,
        )

    @staticmethod
    def selector_kind(request: RecallRequest) -> str | None:
        """Return the exact selector kind represented by one request.

        Returns:
            Selector kind label (`note_id`, `path`, `logical_identity`), or None.
        """
        selector = request.selector
        if selector is None:
            return None
        if isinstance(selector, RecallNoteIdSelector):
            return "note_id"
        if isinstance(selector, RecallPathSelector):
            return "path"
        return "logical_identity"


def lane_scope_keys(
    project: str | None,
    scopes: tuple[ContextScope, ...],
) -> frozenset[tuple[str | None, ContextScope]]:
    """Return atomic (effective_project, scope) pairs covered by one stage query."""
    return frozenset(
        (project if scope is ContextScope.PROJECT else None, scope) for scope in scopes
    )


def lane_scopes(
    resolved: tuple[ContextScope, ...],
    affinity: RecallProjectAffinity,
) -> tuple[ContextScope, ...]:
    """Only explicit related projects can add a new scope after the primary lane."""
    if affinity is RecallProjectAffinity.RELATED:
        return (ContextScope.PROJECT,)
    if affinity is RecallProjectAffinity.GLOBAL:
        return (ContextScope.GLOBAL,)
    return resolved


def _normalize_identity(value: str | None) -> str | None:
    """Normalize an optional identity without collapsing unrelated fields.

    Returns:
        Stripped non-empty identity string, or None.
    """
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


class RecallMatchPolicy:
    """Evaluate, order, and deduplicate candidate recall matches."""

    @staticmethod
    def deduplicate_matches(
        matches: Sequence[RecallMatch],
        limit: int,
    ) -> list[RecallMatch]:
        """Deduplicate canonical contexts while preserving upstream Rust rank order.

        Returns:
            Ordered, deduplicated recall matches capped at `limit`.
        """
        selected: dict[str, tuple[tuple[int, int, int, str], RecallMatch]] = {}
        for seq_idx, item in enumerate(matches):
            canonical_id = item.provenance.canonical_context_id
            promoted = (
                0 if (_is_fallback_match(item) and _is_gate_confident(item)) else 1
            )
            rank_key = (
                promoted,
                _AFFINITY_ORDER[item.provenance.project_affinity],
                seq_idx,
                canonical_id,
            )
            existing = selected.get(canonical_id)
            if existing is None or rank_key < existing[0]:
                selected[canonical_id] = (rank_key, item)
        ordered = sorted(selected.values(), key=lambda pair: pair[0])
        return [item for _, item in ordered[:limit]]

    @staticmethod
    def assess(
        matches: Sequence[RecallMatch], returned: Sequence[RecallMatch] | None = None
    ) -> RecallConfidence:
        """Use all eligible candidates for ambiguity, but only delivered evidence for success."""
        visible = matches if returned is None else returned
        if any(_is_exact_match(item) for item in visible):
            return RecallConfidence(matched=True)
        originals = [item for item in matches if not _is_summary_match(item)]
        if matches and not originals:
            return RecallConfidence(
                matched=False,
                warning="Only derived material matched. Check the original source.",
            )
        if len(originals) > 1:
            warning = _ambiguity(originals)
            if warning:
                return RecallConfidence(matched=False, warning=warning)
        matched = any(_is_gate_confident(item) for item in visible)
        if not matched and any(item.match.partial_fts for item in visible):
            return RecallConfidence(
                matched=False,
                warning="Only part of the query matched. Verify the source before relying on it.",
            )
        return RecallConfidence(matched=matched)

    @staticmethod
    def match_confidence(match: ContextSearchMatch, *, exact: bool) -> float:
        """Derive bounded confidence from existing lane evidence without new ranking.

        Returns:
            Bounded confidence score in `[0.0, 1.0]`.
        """
        if exact:
            return 1.0
        if match.partial_fts:
            return min(max(match.vector_score or 0.0, 0.0), 1.0)
        evidence_scores = tuple(
            min(max(value, 0.0), 1.0)
            for value in (
                match.score,
                match.fts_score,
                match.vector_score,
                match.graph_score,
            )
            if value is not None
        )
        return max(evidence_scores, default=0.0)

    @staticmethod
    def lifecycle_eligible(match: ContextSearchMatch) -> bool:
        """Return whether a match is in the default durable recall lifecycle."""
        return not match.context.is_archived

    @staticmethod
    def metadata_text(match: ContextSearchMatch, key: str) -> str | None:
        """Read an optional revision string without inventing freshness.

        Returns:
            Stripped non-empty string value, or None.
        """
        value: JSONValue | None = match.context.context_metadata.get(key)
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    @classmethod
    def memory_authority(cls, match: ContextSearchMatch) -> str:
        """Return declared source authority or explicit UNKNOWN."""
        declared = cls.metadata_text(match, "authority") or cls.metadata_text(
            match, "source_of_truth"
        )
        if declared is None:
            return "UNKNOWN"
        normalized = declared.upper().replace("-", "_").replace(" ", "_")
        return (
            normalized
            if normalized
            in {
                "CANONICAL",
                "CURRENT_EVIDENCE",
                "DERIVED",
                "HISTORICAL",
                "REFERENCE",
                "UNKNOWN",
            }
            else "UNKNOWN"
        )


class RecallStagePolicy:
    """Classify stage degradation."""

    @staticmethod
    def pack_is_degraded(
        warnings: Sequence[str],
        effective_strategy: RagStrategy,
        requested_strategy: RagStrategy,
    ) -> bool:
        """Classify observable retrieval degradation from existing pack evidence."""
        if (
            requested_strategy in {RagStrategy.HYBRID, RagStrategy.VECTOR_ONLY}
            and effective_strategy is RagStrategy.FTS_ONLY
        ):
            return True
        markers = ("degraded", "unavailable", "reindex_required", "disabled")
        return any(
            any(marker in warning.casefold() for marker in markers)
            for warning in warnings
        )

    @staticmethod
    def exception_name(exc: Exception) -> str:
        """Return a bounded exception class name for trace warnings.

        Returns:
            Exception class name truncated to at most 80 characters.
        """
        return type(exc).__name__[:80]
