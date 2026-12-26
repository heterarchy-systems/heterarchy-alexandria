from __future__ import annotations

from datetime import date
from typing import Annotated

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from app.memory.domain.event_enum.context_enums import (
    ContextGraphDirection,
    ContextGraphSignalType,
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    MemoryFunction,
    RagStrategy,
)
from app.memory.domain.types.context_payload_types import ContextRetrievalSource
from app.memory.interface.schemas.context.context_schema import (
    ContextChunkResponse,
    ContextResponse,
)
from app.shared.schemas.common_schemas import (
    StrictSchemaModel,
    exclude_none_field,
    schema_list_default,
)


def _report_period(value: str) -> str:
    """Accept a calendar day or the publisher's month-relative week key."""
    date.fromisoformat(value[:7] + "-01" if "-W" in value else value)
    return value


def _trim_entity(value: str) -> str:
    """Trim a bounded entity selector and reject whitespace-only input."""
    normalized = value.strip()
    if not normalized:
        raise ValueError("entity must not be blank")
    return normalized


type ReportPeriod = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-([0-9]{2}|W0[1-6])$"),
    AfterValidator(_report_period),
]

type RecallEntity = Annotated[
    str,
    StringConstraints(strict=True, max_length=255),
    AfterValidator(_trim_entity),
]


class ContextSearchRequest(StrictSchemaModel):
    """Payload for RAG context search."""

    query: Annotated[
        str,
        StringConstraints(strict=True, min_length=1),
        Field(description="Query for this context search request."),
    ]
    strategy: Annotated[
        RagStrategy, Field(description="Strategy for this context search request.")
    ] = RagStrategy.HYBRID
    limit: Annotated[
        int, Field(description="Limit for this context search request.", ge=1, le=50)
    ] = 5
    project: Annotated[
        str | None, Field(description="Project for this context search request.")
    ] = None
    kind: Annotated[
        ContextKind | None, Field(description="Kind for this context search request.")
    ] = None
    include_scopes: Annotated[
        list[ContextScope],
        Field(description="Include scopes for this context search request."),
    ] = schema_list_default()
    workspace_id: Annotated[
        str | None,
        Field(description="Workspace identifier for this context search request."),
    ] = None
    agent_id: Annotated[
        str | None,
        Field(description="Agent identifier for this context search request."),
    ] = None
    user_id: Annotated[
        str | None,
        Field(description="User identifier for this context search request."),
    ] = None
    session_id: Annotated[
        str | None,
        Field(description="Session identifier for this context search request."),
    ] = None
    include_lifecycle_statuses: Annotated[
        list[ContextRecallLifecycleStatus],
        Field(
            description="Include lifecycle statuses for this context search request."
        ),
    ] = schema_list_default()
    prefer_memory_functions: Annotated[
        list[MemoryFunction],
        Field(
            description="Soft functional-memory preference in caller-provided priority order."
        ),
    ] = schema_list_default()
    entity: Annotated[
        RecallEntity | None,
        Field(description="Exact entity in project-note frontmatter."),
        exclude_none_field(),
    ] = None

    @model_validator(mode="after")
    def validate_requested_scope_identities(self) -> ContextSearchRequest:
        """Reject explicit scope lanes whose required identity is absent."""
        requirements = (
            (ContextScope.PROJECT, self.project, "MISSING_PROJECT"),
            (ContextScope.AGENT, self.agent_id, "MISSING_AGENT_ID"),
            (ContextScope.USER, self.user_id, "MISSING_USER_ID"),
            (ContextScope.SESSION, self.session_id, "MISSING_SESSION_ID"),
        )
        missing = [
            field_name
            for scope, identity, field_name in requirements
            if scope in self.include_scopes
            and (identity is None or not identity.strip())
        ]
        if missing:
            raise ValueError("scope identity is required: " + ", ".join(missing))
        return self


class ContextGraphEvidenceResponse(StrictSchemaModel):
    """One graph relationship explaining optional recall evidence."""

    signal: Annotated[
        ContextGraphSignalType,
        Field(description="Signal for this context graph evidence response."),
    ]
    relation: Annotated[
        str, Field(description="Relation for this context graph evidence response.")
    ]
    direction: Annotated[
        ContextGraphDirection,
        Field(description="Direction for this context graph evidence response."),
    ]
    source_context_id: Annotated[
        str,
        Field(
            description="Source context identifier for this context graph evidence response."
        ),
    ]
    target_context_id: Annotated[
        str,
        Field(
            description="Target context identifier for this context graph evidence response."
        ),
    ]
    target_title: Annotated[
        str, Field(description="Target title for this context graph evidence response.")
    ]
    distance: Annotated[
        int, Field(description="Distance for this context graph evidence response.")
    ]
    evidence_ref: Annotated[
        str, Field(description="Evidence ref for this context graph evidence response.")
    ]


class ContextSearchMatchResponse(StrictSchemaModel):
    """One retrieved context chunk with scores."""

    context: Annotated[
        ContextResponse,
        Field(description="Context for this context search match response."),
    ]
    chunk: Annotated[
        ContextChunkResponse,
        Field(description="Chunk for this context search match response."),
    ]
    score: Annotated[
        float, Field(description="Score for this context search match response.")
    ]
    fts_score: Annotated[
        float | None,
        Field(description="FTS score for this context search match response."),
    ]
    vector_score: Annotated[
        float | None,
        Field(description="Vector score for this context search match response."),
    ]
    graph_score: Annotated[
        float | None,
        Field(
            description="Graph-aware title relevance score when AUTO graph retrieval reranks this match."
        ),
    ]
    why_retrieved: Annotated[
        str, Field(description="Why retrieved for this context search match response.")
    ]
    canonical_context_id: Annotated[
        str,
        Field(
            description="Canonical context identifier for this context search match response."
        ),
    ]
    lifecycle_status: Annotated[
        ContextRecallLifecycleStatus,
        Field(description="Lifecycle status for this context search match response."),
    ]
    source: Annotated[
        ContextRetrievalSource,
        Field(description="Source for this context search match response."),
    ]
    retrieval_strategy: Annotated[
        RagStrategy,
        Field(description="Retrieval strategy for this context search match response."),
    ]
    graph_evidence: Annotated[
        list[ContextGraphEvidenceResponse] | None,
        Field(description="Graph evidence for this context search match response."),
        exclude_none_field(),
    ] = None
