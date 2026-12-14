"""Persisted Obsidian-to-Context projection integrity readiness response contracts."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from app.memory.domain.entities.context_projection_integrity import (
    ContextProjectionIntegrityFailure,
    ContextProjectionIntegritySnapshot,
)
from app.shared.schemas.common_schemas import StrictSchemaModel, schema_list_default


class ContextProjectionIntegrityFailureResponse(StrictSchemaModel):
    """Aggregated projection failure count exposed by operational readiness."""

    code: Annotated[str, Field(description="Machine-readable projection failure code.")]
    count: Annotated[int, Field(description="Number of failures with this code.", ge=1)]

    @classmethod
    def from_entity(
        cls,
        failure: ContextProjectionIntegrityFailure,
    ) -> ContextProjectionIntegrityFailureResponse:
        """Map one internal projection failure aggregate to the HTTP contract.

        Args:
            failure: Internal projection failure aggregate.

        Returns:
            Strict projection failure response schema.
        """
        return cls(code=failure.code, count=failure.count)


class ContextProjectionIntegritySnapshotResponse(StrictSchemaModel):
    """Persisted full Obsidian-to-Context projection validation state."""

    checked: Annotated[
        bool, Field(description="Whether projection integrity was evaluated.")
    ]
    available: Annotated[
        bool,
        Field(description="Whether a persisted full projection scan is available."),
    ]
    healthy: Annotated[
        bool,
        Field(
            description="Whether the persisted projection scan is current and clean."
        ),
    ]
    source_revision: Annotated[
        str | None,
        Field(
            description="Indexed-note revision validated by the persisted full scan."
        ),
    ] = None
    current_source_revision: Annotated[
        str | None,
        Field(description="Current indexed-note revision observed by readiness."),
    ] = None
    scanned_count: Annotated[
        int, Field(description="Notes scanned by the full projection check.", ge=0)
    ]
    valid_count: Annotated[
        int, Field(description="Notes that projected successfully.", ge=0)
    ]
    invalid_count: Annotated[
        int, Field(description="Notes that failed Context projection.", ge=0)
    ]
    stale: Annotated[
        bool,
        Field(description="Whether age or source revision makes this snapshot stale."),
    ]
    checked_at: Annotated[
        str | None,
        Field(description="ISO-8601 time of the persisted full projection scan."),
    ] = None
    failures: Annotated[
        list[ContextProjectionIntegrityFailureResponse],
        Field(description="Aggregated machine-readable projection failure counts."),
    ] = schema_list_default()

    @classmethod
    def from_entity(
        cls,
        snapshot: ContextProjectionIntegritySnapshot,
    ) -> ContextProjectionIntegritySnapshotResponse:
        """Map projection integrity state to the HTTP contract.

        Args:
            snapshot: Internal projection-integrity snapshot.

        Returns:
            Strict projection-integrity response schema.
        """
        return cls(
            checked=snapshot.checked,
            available=snapshot.available,
            healthy=snapshot.healthy,
            source_revision=snapshot.source_revision,
            current_source_revision=snapshot.current_source_revision,
            scanned_count=snapshot.scanned_count,
            valid_count=snapshot.valid_count,
            invalid_count=snapshot.invalid_count,
            stale=snapshot.stale,
            checked_at=None
            if snapshot.checked_at is None
            else snapshot.checked_at.isoformat(),
            failures=[
                ContextProjectionIntegrityFailureResponse.from_entity(failure)
                for failure in snapshot.failures
            ],
        )
