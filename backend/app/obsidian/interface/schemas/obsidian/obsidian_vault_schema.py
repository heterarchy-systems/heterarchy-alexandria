"""HTTP schemas for Obsidian vault operations."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from app.obsidian.application.service.vault.obsidian_vault_reindex_service import (
    ObsidianVaultReindexReport,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianReindexResult,
)
from app.obsidian.interface.schemas.obsidian.graph.obsidian_graph_projection_schema import (
    ObsidianGraphProjectionRebuildResponse,
)
from app.shared.schemas.common_schemas import StrictSchemaModel, schema_dict_default


class ObsidianReindexResponse(StrictSchemaModel):
    """Vault reindex response."""

    files_seen: Annotated[
        int, Field(description="Files seen for this Obsidian reindex response.")
    ]
    files_indexed: Annotated[
        int, Field(description="Files indexed for this Obsidian reindex response.")
    ]
    files_skipped: Annotated[
        int, Field(description="Files skipped for this Obsidian reindex response.")
    ]
    stale_marked: Annotated[
        int, Field(description="Stale marked for this Obsidian reindex response.")
    ]
    errors: Annotated[
        list[str], Field(description="Errors for this Obsidian reindex response.")
    ]
    skip_reasons: Annotated[
        dict[str, int],
        Field(description="Skip reasons for this Obsidian reindex response."),
    ] = schema_dict_default()
    edge_targets_resolved: Annotated[
        int,
        Field(description="Edge targets resolved for this Obsidian reindex response."),
    ] = 0
    graph_projection: Annotated[
        ObsidianGraphProjectionRebuildResponse | None,
        Field(description="Graph projection for this Obsidian reindex response."),
    ] = None

    @classmethod
    def from_entity(cls, result: ObsidianReindexResult) -> ObsidianReindexResponse:
        """Create schema from entity.

        Args:
            result: Domain reindex result.

        Returns:
            HTTP response schema.
        """
        return cls(
            files_seen=result.files_seen,
            files_indexed=result.files_indexed,
            files_skipped=result.files_skipped,
            stale_marked=result.stale_marked,
            errors=list(result.errors),
            skip_reasons=result.skip_reasons,
            edge_targets_resolved=result.edge_targets_resolved,
        )

    @classmethod
    def from_reindex_report(
        cls,
        report: ObsidianVaultReindexReport,
    ) -> ObsidianReindexResponse:
        """Create schema from a public composite reindex report.

        Args:
            report: Combined PostgreSQL and PostgreSQL graph projection report.

        Returns:
            HTTP response schema with fresh graph projection evidence.
        """
        result = report.vault_index
        return cls(
            files_seen=result.files_seen,
            files_indexed=result.files_indexed,
            files_skipped=result.files_skipped,
            stale_marked=result.stale_marked,
            errors=list(result.errors),
            skip_reasons=result.skip_reasons,
            edge_targets_resolved=result.edge_targets_resolved,
            graph_projection=ObsidianGraphProjectionRebuildResponse.from_entity(
                report.graph_projection
            ),
        )
