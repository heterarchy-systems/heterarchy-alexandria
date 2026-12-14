"""Operational readiness detail schema contracts."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from app.operations.application.readiness.policy.operational_overall_readiness import (
    overall_readiness_status,
)
from app.operations.domain.entities.operational_readiness import (
    OperationalReadinessSnapshot,
)
from app.operations.domain.event_enum.operational_readiness_enums import (
    OperationalOverallStatus,
    OperationalReadinessStatus,
)
from app.operations.interface.schemas.operations.operational_memory_path_schema import (
    ContextProjectionIntegritySnapshotResponse,
)
from app.operations.interface.schemas.operations.operational_readiness_schema import (
    OperationalDatabaseSnapshotResponse,
    OperationalGraphSnapshotResponse,
    OperationalRagSnapshotResponse,
    OperationalVaultSnapshotResponse,
)
from app.shared.schemas.common_schemas import StrictSchemaModel, schema_list_default
from app.shared.schemas.datetime_schemas import AwareTimestamp


class OperationalReadinessSnapshotResponse(StrictSchemaModel):
    """Read-only operational readiness response."""

    status: Annotated[
        OperationalReadinessStatus,
        Field(description="Status for this operational readiness snapshot response."),
    ]
    overall_status: Annotated[
        OperationalOverallStatus,
        Field(
            description="Overall status for this operational readiness snapshot response."
        ),
    ]
    ready: Annotated[
        bool,
        Field(description="Ready for this operational readiness snapshot response."),
    ]
    checked_at: Annotated[
        AwareTimestamp,
        Field(
            description="Checked at for this operational readiness snapshot response."
        ),
    ]
    duration_ms: Annotated[
        int,
        Field(
            description="Duration ms for this operational readiness snapshot response."
        ),
    ]
    vault: Annotated[
        OperationalVaultSnapshotResponse,
        Field(description="Vault for this operational readiness snapshot response."),
    ]
    database: Annotated[
        OperationalDatabaseSnapshotResponse,
        Field(description="Database for this operational readiness snapshot response."),
    ]
    rag: Annotated[
        OperationalRagSnapshotResponse,
        Field(description="RAG for this operational readiness snapshot response."),
    ]
    projection_integrity: Annotated[
        ContextProjectionIntegritySnapshotResponse,
        Field(
            description="Persisted full Obsidian-to-Context projection integrity state."
        ),
    ]
    graph: Annotated[
        OperationalGraphSnapshotResponse,
        Field(description="Graph projection evidence for this readiness snapshot."),
    ]
    warnings: Annotated[
        list[str],
        Field(description="Warnings for this operational readiness snapshot response."),
    ] = schema_list_default()
    blockers: Annotated[
        list[str],
        Field(description="Blockers for this operational readiness snapshot response."),
    ] = schema_list_default()
    next_actions: Annotated[
        list[str],
        Field(
            description="Next actions for this operational readiness snapshot response."
        ),
    ] = schema_list_default()

    @classmethod
    def from_entity(
        cls,
        snapshot: OperationalReadinessSnapshot,
    ) -> OperationalReadinessSnapshotResponse:
        """Create response schema from read model.

        Args:
            snapshot: Operational readiness read model.

        Returns:
            Operational readiness response schema.
        """
        return cls(
            status=snapshot.status,
            overall_status=overall_readiness_status(snapshot),
            ready=snapshot.ready,
            checked_at=snapshot.checked_at,
            duration_ms=snapshot.duration_ms,
            vault=OperationalVaultSnapshotResponse.from_entity(snapshot.vault),
            database=OperationalDatabaseSnapshotResponse.from_entity(snapshot.database),
            rag=OperationalRagSnapshotResponse.from_entity(snapshot.rag),
            projection_integrity=ContextProjectionIntegritySnapshotResponse.from_entity(
                snapshot.projection_integrity
            ),
            graph=OperationalGraphSnapshotResponse.from_entity(snapshot.graph),
            warnings=list(snapshot.warnings),
            blockers=list(snapshot.blockers),
            next_actions=list(snapshot.next_actions),
        )
