"""Readiness and representative read-back verification for recovery runs."""

from __future__ import annotations

from pathlib import Path

import anyio
import anyio.to_thread

from app.memory.application.contexts.records.context_service_ports import (
    ContextRecoveryPort,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSearchQuery
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.operations.application.readiness.operational_readiness_service import (
    GraphProjectionReadinessPort,
    OperationalReadinessService,
)
from app.operations.application.recovery.execution.recovery_run_contracts import (
    ContextRecoveryPortFactory,
    ObsidianRecoverySources,
    ObsidianRecoverySourcesFactory,
    RecoveryDiagnosticCallback,
    resolve_recovery_service,
)
from app.operations.application.recovery.execution.recovery_run_evidence import (
    CurrentCompactUnavailableEvidence,
    RecoveryRunVerificationEvidence,
    RepresentativeReadbackNoteEvidence,
    RepresentativeSearchEvidence,
    RepresentativeSearchFailureEvidence,
    RepresentativeSearchMatchEvidence,
    RepresentativeSearchSuccessEvidence,
)
from app.operations.application.recovery.execution.recovery_run_source_preservation import (
    SourcePreservationResultDict,
    source_preservation_result,
)
from app.operations.domain.entities.recovery_plan import RecoveryPlan
from app.operations.domain.event_enum.recovery_step_enums import (
    RecoveryVerificationWarningCode,
)
from app.shared.infrastructure.database import Database
from app.shared.types.extra_types import JSONObject, JSONValue


class RecoveryRunVerificationService:
    """Verify platform readiness, source preservation, search, and read-back."""

    def __init__(
        self,
        database: Database,
        context_service: ContextRecoveryPort,
        obsidian_sources: ObsidianRecoverySources,
        context_service_factory: ContextRecoveryPortFactory | None = None,
        obsidian_sources_factory: ObsidianRecoverySourcesFactory | None = None,
        *,
        graph_projection_service: GraphProjectionReadinessPort,
        current_compact_reader_callback: RecoveryDiagnosticCallback | None = None,
    ) -> None:
        """Initialize recovery verification dependencies.

        Args:
            database: Shared database coordinator.
            context_service: Context readiness boundary.
            obsidian_sources: Current recovery source capabilities.
            context_service_factory: Optional factory that creates a request-scoped context service.
            obsidian_sources_factory: Optional factory that creates fresh source capabilities.
            graph_projection_service: Graph projection status boundary.
            current_compact_reader_callback: Optional callback probing CURRENT compact availability.
        """
        self._database = database
        self._context_service_factory = context_service_factory or (
            lambda: context_service
        )
        self._obsidian_sources_factory = obsidian_sources_factory or (
            lambda: obsidian_sources
        )
        self._graph_projection_service = graph_projection_service
        self._current_compact_reader_callback = current_compact_reader_callback

    async def verify_readiness(
        self,
        plan: RecoveryPlan,
        *,
        compile_receipt_required: bool = False,
        expected_compile_policy_version: str | None = None,
        expected_compile_plan_fingerprint: str | None = None,
    ) -> JSONObject:
        """Verify runtime readiness, representative search, and source preservation.

        Args:
            plan: Recovery or repair plan being verified.
            compile_receipt_required: Whether compiler receipt evidence is mandatory.
            expected_compile_policy_version: Expected compiler policy version when required.
            expected_compile_plan_fingerprint: Expected compile plan fingerprint when required.

        Returns:
            Verification result with readiness, search, and preservation evidence.

        Raises:
            Exception: Propagates any service or database failure after rolling back the session.
        """
        async with self._database.request_session() as session:
            try:
                context_service = await resolve_recovery_service(
                    self._context_service_factory
                )
                obsidian_sources = await resolve_recovery_service(
                    self._obsidian_sources_factory
                )
                snapshot = await OperationalReadinessService(
                    database=self._database,
                    context_service=context_service,
                    obsidian_vault=obsidian_sources.vault,
                    obsidian_data_integrity=obsidian_sources.data_integrity,
                    ignore_active_recovery_run_id=plan.id,
                    graph_projection_service=self._graph_projection_service,
                    compile_receipt_required=compile_receipt_required,
                    expected_compile_policy_version=expected_compile_policy_version,
                    expected_compile_plan_fingerprint=expected_compile_plan_fingerprint,
                ).snapshot()
                source_path = plan.source_snapshot.representative_path
                relative_path = (
                    None
                    if source_path is None
                    else str(
                        Path(source_path).relative_to(plan.source_snapshot.vault_path)
                    )
                )
                representative = await self._verify_representative_search_evidence(
                    obsidian_sources=obsidian_sources,
                    source_path=relative_path,
                )
            except Exception:
                await session.rollback()
                raise
            await session.commit()
        source_preservation: SourcePreservationResultDict = (
            await anyio.to_thread.run_sync(
                source_preservation_result,
                plan.source_snapshot,
                limiter=anyio.to_thread.current_default_thread_limiter(),
            )
        )
        warnings = list(snapshot.warnings)
        blockers = list(snapshot.blockers)
        if representative.matched is not True:
            warnings.append(
                RecoveryVerificationWarningCode.REPRESENTATIVE_SEARCH_MISSING.value
            )
            blockers.append(
                RecoveryVerificationWarningCode.REPRESENTATIVE_SEARCH_MISSING.value
            )
        if source_preservation["preserved"] is not True:
            warnings.append(
                RecoveryVerificationWarningCode.SOURCE_MARKDOWN_CHANGED.value
            )
            blockers.append(
                RecoveryVerificationWarningCode.SOURCE_MARKDOWN_CHANGED.value
            )
        ready = (
            snapshot.ready
            and representative.matched is True
            and source_preservation["preserved"] is True
        )
        current_compact_included = self._current_compact_reader_callback is not None
        current_compact: JSONValue = None
        if self._current_compact_reader_callback is not None:
            try:
                current_compact = await self._current_compact_reader_callback()
            except Exception as exc:  # pragma: no cover - provider-specific errors
                current_compact = dict[str, JSONValue](
                    **CurrentCompactUnavailableEvidence(
                        error=type(exc).__name__
                    ).to_dict()
                )
                warnings.append(
                    RecoveryVerificationWarningCode.CURRENT_COMPACT_UNAVAILABLE.value,
                )
                blockers.append(
                    RecoveryVerificationWarningCode.CURRENT_COMPACT_UNAVAILABLE.value,
                )
                ready = False
        evidence = RecoveryRunVerificationEvidence(
            status=snapshot.status.value,
            ready=ready,
            warnings=tuple(warnings),
            blockers=tuple(blockers),
            source_preservation=source_preservation,
            representative_search=representative,
            current_compact_included=current_compact_included,
            current_compact=current_compact,
        )
        return dict[str, JSONValue](**evidence.to_dict())

    async def verify_representative_search(
        self,
        obsidian_sources: ObsidianRecoverySources,
        source_path: str | None,
    ) -> JSONObject:
        """Verify actual admitted source retrieval and exact identity read-back.

        Args:
            obsidian_sources: Current canonical read and search owners.
            source_path: Representative managed path from the admitted snapshot.

        Returns:
            Bounded search evidence and canonical id/path/body match.
        """
        evidence = await self._verify_representative_search_evidence(
            obsidian_sources=obsidian_sources,
            source_path=source_path,
        )
        return dict[str, JSONValue](**evidence.to_dict())

    async def _verify_representative_search_evidence(
        self,
        obsidian_sources: ObsidianRecoverySources,
        source_path: str | None,
    ) -> RepresentativeSearchEvidence:
        """Build typed evidence for representative search and identity read-back.

        Args:
            obsidian_sources: Current canonical read and search owners.
            source_path: Representative managed path from the admitted snapshot.

        Returns:
            Immutable success or failure evidence for representative verification.
        """
        if source_path is None:
            return RepresentativeSearchFailureEvidence(
                error="representative_source_missing"
            )
        try:
            source = await obsidian_sources.reader.read_note_by_path(
                relative_path=source_path
            )
            hits = await obsidian_sources.search.search(
                query=ObsidianSearchQuery(query=source.title[:255], limit=5),
                refresh=True,
            )
            by_id = await obsidian_sources.reader.read_note(note_id=source.note_id)
        except Exception as exc:
            return RepresentativeSearchFailureEvidence(error=type(exc).__name__)
        matched = (
            any(
                hit.note.note_id == source.note_id
                and hit.note.relative_path == source_path
                for hit in hits
            )
            and by_id.relative_path == source_path
            and by_id.content_hash == source.content_hash
        )
        return RepresentativeSearchSuccessEvidence(
            query=source.title[:255],
            expected_id=source.note_id,
            expected_path=source_path,
            matched=matched,
            matches=tuple(
                RepresentativeSearchMatchEvidence(
                    id=hit.note.note_id,
                    path=hit.note.relative_path,
                    title=hit.note.title,
                )
                for hit in hits
            ),
            id_read=_representative_readback_note_payload(by_id),
            path_read=_representative_readback_note_payload(source),
        )


def _representative_readback_note_payload(
    note: ObsidianNote,
) -> RepresentativeReadbackNoteEvidence:
    """Build immutable exact identity and body digest evidence.

    Args:
        note: Canonical note read by its owning service.

    Returns:
        Bounded source identity evidence DTO.
    """
    return RepresentativeReadbackNoteEvidence(
        id=note.note_id,
        path=note.relative_path,
        title=note.title,
        content_hash=note.content_hash,
    )
