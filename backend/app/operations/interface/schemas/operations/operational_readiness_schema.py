"""HTTP schemas for operational readiness."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from app.memory.interface.schemas.context.context_index_schema import (
    ContextEmbeddingSourceStatusResponse,
)
from app.memory.interface.schemas.context.context_mapping import source_status_payload
from app.operations.domain.entities.operational_readiness import (
    OperationalDatabaseSnapshot,
    OperationalGraphSnapshot,
    OperationalRagSnapshot,
    OperationalVaultSnapshot,
)
from app.shared.schemas.common_schemas import StrictSchemaModel, schema_list_default
from app.shared.types.extra_types import JSONObject


class OperationalVaultSnapshotResponse(StrictSchemaModel):
    """Vault state in the operational readiness response."""

    exists: Annotated[
        bool, Field(description="Exists for this operational vault snapshot response.")
    ]
    readable: Annotated[
        bool,
        Field(description="Readable for this operational vault snapshot response."),
    ]
    vault_path: Annotated[
        str,
        Field(description="Vault path for this operational vault snapshot response."),
    ]
    alexandria_root: Annotated[
        str,
        Field(
            description="Alexandria root for this operational vault snapshot response."
        ),
    ]
    alexandria_root_exists: Annotated[
        bool,
        Field(
            description="Alexandria root exists for this operational vault snapshot response."
        ),
    ]
    indexed_notes: Annotated[
        int | None,
        Field(
            description="Indexed notes for this operational vault snapshot response."
        ),
    ]
    stale_notes: Annotated[
        int | None,
        Field(description="Stale notes for this operational vault snapshot response."),
    ]
    error_notes: Annotated[
        int | None,
        Field(description="Error notes for this operational vault snapshot response."),
    ]

    @classmethod
    def from_entity(
        cls,
        snapshot: OperationalVaultSnapshot,
    ) -> OperationalVaultSnapshotResponse:
        """Create response schema from read model.

        Args:
            snapshot: Vault readiness read model.

        Returns:
            Vault response schema.
        """
        return cls(
            exists=snapshot.exists,
            readable=snapshot.readable,
            vault_path=snapshot.vault_path,
            alexandria_root=snapshot.alexandria_root,
            alexandria_root_exists=snapshot.alexandria_root_exists,
            indexed_notes=snapshot.indexed_notes,
            stale_notes=snapshot.stale_notes,
            error_notes=snapshot.error_notes,
        )


class OperationalDatabaseSnapshotResponse(StrictSchemaModel):
    """Database state in the operational readiness response."""

    reachable: Annotated[
        bool,
        Field(description="Reachable for this operational database snapshot response."),
    ]
    integrity: Annotated[
        str,
        Field(description="Integrity for this operational database snapshot response."),
    ]
    schema_version: Annotated[
        str | None,
        Field(
            description="Schema version for this operational database snapshot response."
        ),
    ]
    corruption_detected: Annotated[
        bool,
        Field(
            description="Corruption detected for this operational database snapshot response."
        ),
    ] = False

    @classmethod
    def from_entity(
        cls,
        snapshot: OperationalDatabaseSnapshot,
    ) -> OperationalDatabaseSnapshotResponse:
        """Create response schema from read model.

        Args:
            snapshot: Database readiness read model.

        Returns:
            Database response schema.
        """
        return cls(
            reachable=snapshot.reachable,
            integrity=snapshot.integrity,
            schema_version=snapshot.schema_version,
            corruption_detected=snapshot.corruption_detected,
        )


class OperationalGraphSnapshotResponse(StrictSchemaModel):
    """Graph projection status evidence."""

    status: Annotated[str, Field(description="Graph projection status.")]
    enabled: Annotated[bool, Field(description="Whether graph projection is enabled.")]
    node_count: Annotated[int | None, Field(description="Observed graph node count.")]
    edge_count: Annotated[int | None, Field(description="Observed graph edge count.")]
    run_id: Annotated[
        str | None, Field(description="Graph projection activation run id.")
    ]
    projection_revision: Annotated[
        str | None,
        Field(description="Graph projection activation revision."),
    ]
    warnings: Annotated[list[str], Field(description="Graph status warnings.")] = (
        schema_list_default()
    )
    recommended_operation: Annotated[
        str | None,
        Field(description="Detail API that lists the exact graph issues."),
    ] = None

    @classmethod
    def from_entity(
        cls,
        snapshot: OperationalGraphSnapshot,
    ) -> OperationalGraphSnapshotResponse:
        """Map graph status evidence to the HTTP contract."""
        return cls(
            status=snapshot.status,
            enabled=snapshot.enabled,
            node_count=snapshot.node_count,
            edge_count=snapshot.edge_count,
            run_id=snapshot.run_id,
            projection_revision=snapshot.projection_revision,
            warnings=list(snapshot.warnings),
            recommended_operation=snapshot.recommended_operation,
        )


class OperationalRagSnapshotResponse(StrictSchemaModel):
    """RAG state in the operational readiness response."""

    fts: Annotated[
        str, Field(description="FTS for this operational RAG snapshot response.")
    ]
    vector: Annotated[
        str, Field(description="Vector for this operational RAG snapshot response.")
    ]
    embedding: Annotated[
        str, Field(description="Embedding for this operational RAG snapshot response.")
    ]
    effective_strategy: Annotated[
        str,
        Field(
            description="Effective strategy for this operational RAG snapshot response."
        ),
    ]
    model_name: Annotated[
        str, Field(description="Model name for this operational RAG snapshot response.")
    ]
    dimensions: Annotated[
        int, Field(description="Dimensions for this operational RAG snapshot response.")
    ]
    fingerprint: Annotated[
        JSONObject | None,
        Field(description="Fingerprint for this operational RAG snapshot response."),
    ]
    source_statuses: Annotated[
        list[ContextEmbeddingSourceStatusResponse],
        Field(
            description="Source statuses for this operational RAG snapshot response."
        ),
    ] = schema_list_default()
    warnings: Annotated[
        list[str],
        Field(description="Warnings for this operational RAG snapshot response."),
    ] = schema_list_default()

    @classmethod
    def from_entity(
        cls,
        snapshot: OperationalRagSnapshot,
    ) -> OperationalRagSnapshotResponse:
        """Create response schema from read model.

        Args:
            snapshot: RAG readiness read model.

        Returns:
            RAG response schema.
        """
        return cls(
            fts=snapshot.fts.value,
            vector=snapshot.vector.value,
            embedding=snapshot.embedding.value,
            effective_strategy=snapshot.effective_strategy.value,
            model_name=snapshot.model_name,
            dimensions=snapshot.dimensions,
            fingerprint=snapshot.fingerprint,
            source_statuses=[
                ContextEmbeddingSourceStatusResponse.model_validate(
                    source_status_payload(status)
                )
                for status in snapshot.source_statuses
            ],
            warnings=list(snapshot.warnings),
        )
