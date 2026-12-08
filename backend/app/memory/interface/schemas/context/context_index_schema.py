from __future__ import annotations

from typing import Annotated

from pydantic import Field

from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.shared.schemas.common_schemas import StrictSchemaModel, schema_list_default
from app.shared.types.extra_types import JSONObject


class ContextEmbeddingSourceStatusResponse(StrictSchemaModel):
    """Source-level embedding fingerprint diagnostics."""

    source_name: Annotated[
        str,
        Field(
            description="Source name for this context embedding source status response."
        ),
    ]
    status: Annotated[
        RagHealthState,
        Field(description="Status for this context embedding source status response."),
    ]
    total_rows: Annotated[
        int,
        Field(
            description="Total rows for this context embedding source status response."
        ),
    ]
    current_rows: Annotated[
        int,
        Field(
            description="Current rows for this context embedding source status response."
        ),
    ]
    stale_rows: Annotated[
        int,
        Field(
            description="Stale rows for this context embedding source status response."
        ),
    ]
    missing_rows: Annotated[
        int,
        Field(
            description="Missing rows for this context embedding source status response."
        ),
    ]
    current_fingerprint: Annotated[
        JSONObject,
        Field(
            description="Current fingerprint for this context embedding source status response."
        ),
    ]
    stored_fingerprints: Annotated[
        list[JSONObject],
        Field(
            description="Stored fingerprints for this context embedding source status response."
        ),
    ]


class RagStatusResponse(StrictSchemaModel):
    """Context RAG health response."""

    fts: Annotated[
        RagHealthState, Field(description="FTS for this RAG status response.")
    ]
    vector: Annotated[
        RagHealthState, Field(description="Vector for this RAG status response.")
    ]
    embedding: Annotated[
        RagHealthState, Field(description="Embedding for this RAG status response.")
    ]
    default_strategy: Annotated[
        RagStrategy, Field(description="Default strategy for this RAG status response.")
    ]
    model_name: Annotated[
        str, Field(description="Model name for this RAG status response.")
    ]
    dimensions: Annotated[
        int, Field(description="Dimensions for this RAG status response.")
    ]
    fingerprint: Annotated[
        JSONObject | None,
        Field(description="Fingerprint for this RAG status response."),
    ]
    warnings: Annotated[
        list[str], Field(description="Warnings for this RAG status response.")
    ]
    source_statuses: Annotated[
        list[ContextEmbeddingSourceStatusResponse],
        Field(description="Source statuses for this RAG status response."),
    ] = schema_list_default()
