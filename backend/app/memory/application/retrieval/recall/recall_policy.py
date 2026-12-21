"""Pure policy helpers for bounded high-level recall."""

from __future__ import annotations

from collections.abc import Sequence

from app.memory.application.retrieval.recall.recall_request_cache import (
    cached_scope_identity,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ScopeIdentity,
    project_less_scope_boundary,
)
from app.memory.domain.contracts.recall_contracts import RecallRequest
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.entities.recall import RecallMatch, RecallStageTrace
from app.memory.domain.event_enum.context_enums import (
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
CONFIDENCE_THRESHOLD = 0.5
FTS_GATE_THRESHOLD = 0.14
VECTOR_GATE_THRESHOLD = 0.9490


_AFFINITY_ORDER = {
    RecallProjectAffinity.PRIMARY: 0,
    RecallProjectAffinity.RELATED: 1,
    RecallProjectAffinity.GLOBAL: 2,
}

_FALLBACK_ROUTES = frozenset(
    {
        RecallRoute.RELATED_PROJECT_FTS,
        RecallRoute.RELATED_PROJECT_SEMANTIC,
        RecallRoute.GLOBAL_FTS,
        RecallRoute.GLOBAL_SEMANTIC,
    }
)


def _is_gate_confident(item: RecallMatch) -> bool:
    """Return whether one recall match clears the calibrated confidence gate."""
    provenance = item.provenance
    if (
        provenance.route is RecallRoute.EXACT_SELECTOR
        or provenance.exact_contribution is not None
    ):
        return True
    if provenance.fts_score is not None and provenance.fts_score >= FTS_GATE_THRESHOLD:
        return True
    return (
        provenance.vector_score is not None
        and provenance.vector_score >= VECTOR_GATE_THRESHOLD
    )


def _is_fallback_match(item: RecallMatch) -> bool:
    """Return whether one recall match came from a non-primary fallback stage."""
    provenance = item.provenance
    return provenance.route in _FALLBACK_ROUTES or (
        provenance.route is RecallRoute.TEMPORAL_HISTORICAL
        and provenance.project_affinity is not RecallProjectAffinity.PRIMARY
    )


class RecallScopePolicy:
    """Validate recall requests and derive scope routing identities."""

    @classmethod
    def validated_request(cls, request: RecallRequest) -> RecallRequest:
        """Validate internal limits and normalize identity strings once.

        Args:
            request: Raw recall request contract.

        Returns:
            Normalized and validated recall request.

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
        identities = {
            "project": _normalize_identity(request.project),
            "workspace_id": _normalize_identity(request.workspace_id),
            "agent_id": _normalize_identity(request.agent_id),
            "session_id": _normalize_identity(request.session_id),
            "user_id": _normalize_identity(request.user_id),
        }
        return RecallRequest(
            query=query,
            limit=request.limit,
            scope_mode=request.scope_mode,
            include_scopes=tuple(dict.fromkeys(request.include_scopes)),
            project=identities["project"],
            workspace_id=identities["workspace_id"],
            agent_id=identities["agent_id"],
            session_id=identities["session_id"],
            user_id=identities["user_id"],
            related_projects=related,
            selector=request.selector,
            as_of=request.as_of,
            kind=request.kind,
            include_lifecycle_statuses=tuple(
                dict.fromkeys(request.include_lifecycle_statuses)
            ),
        )

    @staticmethod
    def resolve_scope_identity(
        request: RecallRequest,
    ) -> tuple[ScopeIdentity, tuple[ContextScope, ...], tuple[str, ...]]:
        """Resolve AUTO lanes or validate STRICT lanes through existing authority.

        Args:
            request: Validated recall request contract.

        Returns:
            Tuple of validated scope identity, active recall scopes, and skipped scope markers.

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
            available.append(ContextScope.GLOBAL)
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
    def route_scopes(
        request: RecallRequest,
        resolved_scopes: tuple[ContextScope, ...],
        *,
        project: str | None,
    ) -> tuple[ContextScope, ...]:
        """Preserve STRICT lanes while deriving AUTO lanes per project route.

        Args:
            request: Validated recall request contract.
            resolved_scopes: Resolved scope tuple for the request.
            project: Project identifier for the current route stage.

        Returns:
            Tuple of scopes to include in the current stage query.
        """
        if request.scope_mode is RecallScopeMode.STRICT:
            return resolved_scopes
        scopes = [ContextScope.PROJECT]  # project-less PROJECT means every project
        for scope, identity in (
            (ContextScope.AGENT, request.agent_id),
            (ContextScope.SESSION, request.session_id),
            (ContextScope.USER, request.user_id),
        ):
            if identity is not None:
                scopes.append(scope)
        scopes.append(ContextScope.GLOBAL)
        return tuple(dict.fromkeys(scopes))

    @staticmethod
    def historical_lifecycle_statuses(
        request: RecallRequest,
    ) -> tuple[ContextRecallLifecycleStatus, ...]:
        """Include stored lifecycle rows needed for as-of temporal filtering.

        Args:
            request: Validated recall request contract.

        Returns:
            Tuple of lifecycle statuses to include during historical recall.
        """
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
    def canonical_lane_key(
        project: str | None,
        scopes: tuple[ContextScope, ...],
    ) -> tuple[str | None, tuple[ContextScope, ...]]:
        """Return a canonical stage lane key dropping unused project identity.

        Args:
            project: Optional stage project identifier.
            scopes: Scope tuple executed by the stage.

        Returns:
            Tuple of effective project (None unless PROJECT scope is present) and scopes.
        """
        effective_project = project if ContextScope.PROJECT in scopes else None
        return (effective_project, scopes)

    @staticmethod
    def selector_kind(request: RecallRequest) -> str | None:
        """Return the exact selector kind represented by one request.

        Args:
            request: Validated recall request contract.

        Returns:
            Selector kind label (`note_id`, `path`, `logical_identity`), or None.
        """
        selector = request.selector
        if selector is None:
            return None
        if selector.note_id is not None and selector.note_id.strip():
            return "note_id"
        if selector.path is not None and selector.path.strip():
            return "path"
        return "logical_identity"


def lane_scope_keys(
    project: str | None,
    scopes: tuple[ContextScope, ...],
) -> frozenset[tuple[str | None, ContextScope]]:
    """Return atomic (effective_project, scope) pairs covered by one stage query.

    Args:
        project: Optional stage project identifier.
        scopes: Scope tuple executed by the stage.

    Returns:
        Frozen set of canonical project-qualified scope pairs.
    """
    return frozenset(
        (project if scope is ContextScope.PROJECT else None, scope) for scope in scopes
    )


def strip_covered_global_scope(
    scopes: tuple[ContextScope, ...],
    covered_scopes: set[ContextScope],
) -> tuple[ContextScope, ...]:
    """Remove GLOBAL from fallback stage scopes once an attempted stage covered it.

    Args:
        scopes: Candidate stage scope tuple.
        covered_scopes: Scopes already covered by prior attempted stages.

    Returns:
        Scope tuple with GLOBAL removed if already covered.
    """
    if ContextScope.GLOBAL not in covered_scopes:
        return scopes
    return tuple(scope for scope in scopes if scope is not ContextScope.GLOBAL)


def _normalize_identity(value: str | None) -> str | None:
    """Normalize an optional identity without collapsing unrelated fields.

    Args:
        value: Optional raw identity string.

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

        Args:
            matches: Candidate recall matches across executed stages.
            limit: Maximum number of matches to retain.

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
    def has_confident(matches: Sequence[RecallMatch]) -> bool:
        """Return whether one match clears the calibrated lane confidence gate.

        Args:
            matches: Candidate recall matches accumulated so far.

        Returns:
            True if at least one match clears the calibrated exact/FTS/vector gate.
        """
        return any(_is_gate_confident(item) for item in matches)

    @staticmethod
    def match_confidence(match: ContextSearchMatch, *, exact: bool) -> float:
        """Derive bounded confidence from existing lane evidence without new ranking.

        Args:
            match: Context search match.
            exact: Whether the match was resolved via an exact selector.

        Returns:
            Bounded confidence score in `[0.0, 1.0]`.
        """
        if exact:
            return 1.0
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
        """Return whether a match is in the default durable recall lifecycle.

        Args:
            match: Context search match.

        Returns:
            True if the match is unarchived.
        """
        return not match.context.is_archived

    @staticmethod
    def metadata_text(match: ContextSearchMatch, key: str) -> str | None:
        """Read an optional revision string without inventing freshness.

        Args:
            match: Context search match.
            key: Metadata key to read from `context_metadata`.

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
        """Return declared source authority or explicit UNKNOWN.

        Args:
            match: Context search match.

        Returns:
            Normalized authority classification label.
        """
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
    """Classify stage degradation and record stage trace state."""

    @staticmethod
    def pack_is_degraded(
        warnings: Sequence[str],
        effective_strategy: RagStrategy,
        requested_strategy: RagStrategy,
    ) -> bool:
        """Classify observable retrieval degradation from existing pack evidence.

        Args:
            warnings: Diagnostic warnings emitted during retrieval.
            effective_strategy: Strategy actually executed by the retrieval lane.
            requested_strategy: Strategy requested for the retrieval stage.

        Returns:
            True if the stage degraded from vector/hybrid or emitted degradation warnings.
        """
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

        Args:
            exc: Caught stage exception.

        Returns:
            Exception class name truncated to at most 80 characters.
        """
        return type(exc).__name__[:80]

    @staticmethod
    def record_stage_state(
        trace: RecallStageTrace,
        warnings: list[str],
        degraded_subsystems: list[str],
    ) -> None:
        """Accumulate stage warnings and degradation markers.

        Args:
            trace: Completed stage execution trace.
            warnings: Mutable list of accumulated recall warnings.
            degraded_subsystems: Mutable list of degraded subsystem identifiers.
        """
        warnings.extend(trace.warnings)
        if trace.degraded:
            degraded_subsystems.append(trace.route.value)
