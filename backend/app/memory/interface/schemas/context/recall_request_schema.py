"""Pydantic HTTP and MCP request contracts for high-level memory recall."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.memory.domain.contracts.recall_contracts import (
    RecallExactSelector,
    RecallLogicalIdentitySelector,
    RecallNoteIdSelector,
    RecallPathSelector,
    RecallRequest,
)
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.recall_enums import RecallScopeMode
from app.memory.interface.schemas.context.context_search_schema import (
    RecallEntity,
    ReportPeriod,
)
from app.obsidian.interface.schemas.obsidian.obsidian_logical_identity_schema import (
    ObsidianLogicalIdentitySchema,
)
from app.shared.schemas.common_schemas import (
    StrictSchemaModel,
    exclude_none_field,
    schema_list_default,
)
from app.shared.schemas.datetime_schemas import AwareTimestamp
from app.shared.types.types_convert_utils import enum_value


class RecallExactSelectorRequest(StrictSchemaModel):
    """Optional source selector evaluated before retrieval-index search."""

    note_id: Annotated[
        str | None,
        Field(description="Note ID.", max_length=512),
        exclude_none_field(),
    ] = None
    path: Annotated[
        str | None,
        Field(
            description="Vault-relative path.",
            max_length=2048,
        ),
        exclude_none_field(),
    ] = None
    logical_identity: Annotated[
        ObsidianLogicalIdentitySchema | None,
        Field(description="Report identity."),
        exclude_none_field(),
    ] = None

    @field_validator("note_id", "path")
    @classmethod
    def normalize_selector_text(cls, value: str | None) -> str | None:
        """Normalize optional exact selector text."""
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def require_selector(self) -> RecallExactSelectorRequest:
        """Require one concrete exact selector."""
        self._validate_identity()
        return self

    def _validate_identity(self) -> None:
        selected = sum(
            (
                self.note_id is not None,
                self.path is not None,
                self.logical_identity is not None,
            )
        )
        if selected != 1:
            raise ValueError(
                "exact_selector requires exactly one of note_id, path, or logical_identity"
            )

    def to_contract(self) -> RecallExactSelector:
        """Convert the boundary selector into its typed domain contract."""
        self._validate_identity()
        if self.note_id is not None:
            return RecallNoteIdSelector(note_id=self.note_id)
        if self.path is not None:
            return RecallPathSelector(path=self.path)
        if self.logical_identity is not None:
            return RecallLogicalIdentitySelector(
                logical_identity=self.logical_identity.to_identity()
            )
        raise ValueError(
            "exact_selector requires exactly one of note_id, path, or logical_identity"
        )


class RecallRequestSchema(StrictSchemaModel):
    """High-level recall request with AUTO and STRICT scope modes."""

    query: Annotated[
        str,
        StringConstraints(strict=True, min_length=1, max_length=10000),
        Field(description="Recall query."),
    ]
    limit: Annotated[
        int,
        Field(ge=1, le=50),
    ] = 5
    scope_mode: Annotated[
        RecallScopeMode,
        Field(description="STRICT requires explicit private identities."),
    ] = RecallScopeMode.AUTO
    include_scopes: Annotated[
        list[ContextScope],
        Field(description="Only search these scopes."),
    ] = schema_list_default()
    project: Annotated[
        str | None,
        Field(description="Primary project identity for recall.", max_length=512),
        exclude_none_field(),
    ] = None
    workspace_id: Annotated[
        str | None,
        Field(max_length=512),
        exclude_none_field(),
    ] = None
    agent_id: Annotated[
        str | None,
        Field(max_length=512),
        exclude_none_field(),
    ] = None
    session_id: Annotated[
        str | None,
        Field(max_length=512),
        exclude_none_field(),
    ] = None
    user_id: Annotated[
        str | None,
        Field(max_length=512),
        exclude_none_field(),
    ] = None
    related_projects: Annotated[
        list[str],
        Field(max_length=4),
    ] = schema_list_default()
    exact_selector: Annotated[
        RecallExactSelectorRequest | None,
        Field(description="One ID, path or logical key."),
        exclude_none_field(),
    ] = None
    exact_only: Annotated[
        bool,
        Field(
            description="Require exact_selector. Never search on a miss.",
            exclude_if=lambda value: not value,
        ),
    ] = False
    strategy: Annotated[
        RagStrategy,
        Field(exclude_if=lambda value: value == RagStrategy.HYBRID),
    ] = RagStrategy.HYBRID
    report_period: Annotated[ReportPeriod | None, exclude_none_field()] = None
    entity: Annotated[
        RecallEntity | None,
        Field(description="Exact entity in project-note frontmatter."),
        exclude_none_field(),
    ] = None
    known_at: Annotated[
        AwareTimestamp | None,
        Field(description="Cutoff for as_of. Dated contexts only."),
        exclude_none_field(),
    ] = None
    as_of: Annotated[
        AwareTimestamp | None,
        Field(description="Validity instant."),
        exclude_none_field(),
    ] = None
    kind: Annotated[
        ContextKind | None,
        exclude_none_field(),
    ] = None
    include_lifecycle_statuses: Annotated[
        list[ContextRecallLifecycleStatus],
        Field(description="Lifecycle filter."),
    ] = schema_list_default()

    @field_validator(
        "query", "project", "workspace_id", "agent_id", "session_id", "user_id"
    )
    @classmethod
    def normalize_identity_text(cls, value: str | None) -> str | None:
        """Normalize request query and optional identity text."""
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("related_projects")
    @classmethod
    def normalize_related_projects(cls, value: list[str]) -> list[str]:
        """Normalize and bound related-project expansion inputs."""
        normalized = list(dict.fromkeys(item.strip() for item in value if item.strip()))
        if len(normalized) > 4:
            raise ValueError("related_projects must contain at most 4 projects")
        return normalized

    def to_contract(self) -> RecallRequest:
        """Convert the external schema into the internal typed request."""
        return RecallRequest(
            query=self.query,
            limit=self.limit,
            scope_mode=enum_value(self.scope_mode, RecallScopeMode, "scope_mode"),
            include_scopes=tuple(
                enum_value(item, ContextScope, "include_scopes")
                for item in self.include_scopes
            ),
            project=self.project,
            workspace_id=self.workspace_id,
            agent_id=self.agent_id,
            session_id=self.session_id,
            user_id=self.user_id,
            related_projects=tuple(self.related_projects),
            selector=(
                None
                if self.exact_selector is None
                else self.exact_selector.to_contract()
            ),
            exact_only=self.exact_only,
            as_of=self.as_of,
            known_at=self.known_at,
            report_period=self.report_period,
            entity=self.entity,
            strategy=enum_value(self.strategy, RagStrategy, "strategy"),
            kind=(
                None
                if self.kind is None
                else enum_value(self.kind, ContextKind, "kind")
            ),
            include_lifecycle_statuses=tuple(
                enum_value(
                    item,
                    ContextRecallLifecycleStatus,
                    "include_lifecycle_statuses",
                )
                for item in self.include_lifecycle_statuses
            ),
        )
