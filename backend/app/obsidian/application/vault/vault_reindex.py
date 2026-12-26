"""Rebuild the Obsidian vault index from canonical Markdown sources."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

import anyio.to_thread

from app.obsidian.application.notes.lifecycle.obsidian_context_reindex_manifest import (
    ContextReindexCandidate,
    supersedes_context_id,
)
from app.obsidian.application.notes.obsidian_note_indexer import note_index_from_path
from app.obsidian.application.vault.compile_inputs import VaultCompileInputMapper
from app.obsidian.application.vault.index_errors import VaultIndexDiagnostics
from app.obsidian.application.vault.vault_lifecycle_contracts import (
    ObsidianMarkSupersededHook,
)
from app.obsidian.application.vault.vault_reindex_scanner import VaultReindexScanner
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianIndexError,
    ObsidianReindexResult,
)
from app.obsidian.domain.repositories.index import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfig,
    ObsidianVaultConfigStore,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIndexWriteError,
    ObsidianValidationError,
)
from app.shared.infrastructure.native_compute.native_compile_plan import (
    CompilePlanResult,
    create_native_compile_plan_provider,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ActiveEmbeddingFingerprint:
    """Explicit active embedding policy fingerprint key."""

    key: str


@dataclass(frozen=True, slots=True, kw_only=True)
class VectorEmbeddingDisabled:
    """Explicit disabled-vector mode (distinct from missing DI)."""


type EmbeddingFingerprintPolicy = ActiveEmbeddingFingerprint | VectorEmbeddingDisabled


@dataclass(slots=True)
class _ReindexDiagnostics:
    """Mutable accumulator for per-note errors collected during one reindex run."""

    errors: list[str] = field(default_factory=list)
    details: list[ObsidianIndexError] = field(default_factory=list)


class VaultReindexExecutor:
    """Run one serialized vault index rebuild using borrowed runtime authorities."""

    def __init__(
        self,
        repository: ObsidianIndexRepositories,
        vault_config_store: ObsidianVaultConfigStore,
        note_id_from_existing_file: Callable[[Path], str | None],
        mark_context_superseded: ObsidianMarkSupersededHook,
        context_reindex_hook: Callable[[], Awaitable[None]] | None,
        embedding_fingerprint_policy: EmbeddingFingerprintPolicy,
        root_path: Callable[[ObsidianVaultConfig], Path],
    ) -> None:
        """Bind the existing repositories, hooks, and pure compile mapper.

        Args:
            embedding_fingerprint_policy: Explicit active fingerprint or disabled-vector policy.
            root_path: Existing managed-root resolver owned by the lifecycle service.
        """
        self._repository = repository
        self._vault_config_store = vault_config_store
        self._note_id_from_existing_file = note_id_from_existing_file
        self._mark_context_superseded = mark_context_superseded
        self._context_reindex_hook = context_reindex_hook
        self._embedding_fingerprint_policy = embedding_fingerprint_policy
        self._root_path = root_path
        self._compile_inputs = VaultCompileInputMapper()
        self._index_diagnostics = VaultIndexDiagnostics(repository.errors)

    async def run(self) -> ObsidianReindexResult:
        """Run one vault scan while the shared maintenance lease is held."""
        config = self._vault_config_store.current()
        limiter = anyio.to_thread.current_default_thread_limiter()
        root, root_exists = await anyio.to_thread.run_sync(
            partial(_resolve_existing_root, self._root_path, config),
            limiter=limiter,
        )
        if not root_exists:
            if any(await self._repository.state.count_by_status()):
                raise ObsidianValidationError("Alexandria Obsidian root is unavailable")
            # An empty, not-yet-created vault is valid on the first write.
            return ObsidianReindexResult(
                files_seen=0,
                files_indexed=0,
                files_skipped=0,
                stale_marked=0,
                errors=("Alexandria Obsidian root does not exist",),
                plan_fingerprint=None,
                policy_version=None,
            )
        incremental_states = (
            await self._repository.compilation.list_incremental_document_states()
        )
        previous_by_path = {state.relative_path: state for state in incremental_states}
        if isinstance(self._embedding_fingerprint_policy, VectorEmbeddingDisabled):
            current_embedding_fingerprint_key = "__embedding_disabled__"
            previous_embedding_fingerprint_key = current_embedding_fingerprint_key
        else:
            current_embedding_fingerprint_key = self._embedding_fingerprint_policy.key
            previous_embedding_fingerprint_key = (
                await self._repository.compilation.read_compiled_embedding_fingerprint_key()
                or "__embedding_incomplete__"
            )
        scanner = VaultReindexScanner(
            note_indexer=note_index_from_path,
            note_id_from_existing_file=self._note_id_from_existing_file,
        )
        scan = await anyio.to_thread.run_sync(
            partial(
                scanner.scan,
                vault_path=config.vault_path,
                alexandria_root=config.alexandria_root,
                root=root,
                previous_by_path=previous_by_path,
            ),
            limiter=limiter,
        )
        if not scan.seen_paths and any(
            state.frontmatter.get("available_at") for state in incremental_states
        ):
            raise ObsidianValidationError(
                "Empty vault root cannot establish deletion of dated evidence"
            )
        diagnostics = _ReindexDiagnostics()
        for scan_error in scan.errors:
            await self._index_diagnostics.record(
                relative_path=scan_error.relative_path,
                context_id=scan_error.context_id,
                error=scan_error.error,
                errors=diagnostics.errors,
                details=diagnostics.details,
            )
        files_skipped = 0
        skip_reasons: dict[str, int] = {}
        for unmanaged_path in scan.unmanaged_paths:
            await self._repository.errors.clear_index_error(unmanaged_path)
            files_skipped += 1
            skip_reasons["missing_alexandria_frontmatter"] = (
                skip_reasons.get("missing_alexandria_frontmatter", 0) + 1
            )
        embedding_policy_changed = (
            previous_embedding_fingerprint_key != current_embedding_fingerprint_key
        )
        policy = self._compile_inputs.policy(current_embedding_fingerprint_key)
        current_documents = [
            self._compile_inputs.document(candidate)
            for candidate in scan.parsed_candidates
        ]
        current_documents.extend(
            self._compile_inputs.unchanged_document(
                state,
                include_details=embedding_policy_changed,
            )
            for state in scan.unchanged_states
        )
        current_documents.sort(key=lambda document: document["relative_path"])
        compile_provider = create_native_compile_plan_provider()
        previous_snapshot = self._compile_inputs.previous_snapshot(
            states=incremental_states,
            embedding_fingerprint_key=previous_embedding_fingerprint_key,
        )
        plan: CompilePlanResult = await anyio.to_thread.run_sync(
            partial(
                compile_provider.compile,
                policy=policy,
                current_documents=current_documents,
                previous=previous_snapshot,
            ),
            limiter=limiter,
        )
        for diagnostic in plan["diagnostics"]:
            await self._index_diagnostics.record(
                relative_path=diagnostic["relative_path"],
                context_id=diagnostic["context_id"],
                error=ValueError(diagnostic["message"]),
                errors=diagnostics.errors,
                details=diagnostics.details,
            )
        indexed_candidates, edge_targets_resolved = await self._upsert_planned(
            plan, scan.parsed_candidates, diagnostics
        )
        files_indexed = await self._reconcile_supersedes(
            indexed_candidates, diagnostics
        )
        stale_marked = await self._repository.writes.mark_documents_stale(
            tuple(
                removal["relative_path"]
                for removal in plan["removals"]
                if removal["relative_path"] not in scan.seen_paths
            )
        )
        embedding_invalidated_documents = sum(
            1
            for upsert in plan["upserts"]
            if upsert["embedding"]["action"] == "REEMBED"
        )
        if self._context_reindex_hook is not None:
            await self._context_reindex_hook()
        return ObsidianReindexResult(
            files_seen=scan.files_seen,
            files_indexed=files_indexed,
            files_skipped=files_skipped,
            stale_marked=stale_marked,
            errors=tuple(diagnostics.errors),
            error_details=tuple(diagnostics.details),
            skip_reasons=skip_reasons,
            edge_targets_resolved=edge_targets_resolved,
            plan_fingerprint=plan["plan_fingerprint"],
            policy_version=plan["policy_version"],
            embedding_invalidated_documents=embedding_invalidated_documents,
            diagnostic_count=len(plan["diagnostics"]),
        )

    async def _upsert_planned(
        self,
        plan: CompilePlanResult,
        candidates: Sequence[ContextReindexCandidate],
        diagnostics: _ReindexDiagnostics,
    ) -> tuple[list[ContextReindexCandidate], int]:
        """Index accepted upserts and count the edge targets the plan resolved."""
        candidate_by_path = {
            candidate.payload.relative_path: candidate for candidate in candidates
        }
        indexed: list[ContextReindexCandidate] = []
        edge_targets_resolved = 0
        for upsert in plan["upserts"]:
            candidate = candidate_by_path.get(upsert["relative_path"])
            if (
                candidate is None
                or upsert["action"] == "EMBEDDING_ONLY"
                or not upsert["manifest_accepted"]
            ):
                continue
            edge_targets = {
                edge["edge_id"]: edge["target_note_id"]
                for edge in upsert["edges"]
                if edge["resolution"] == "RESOLVED" and edge["target_note_id"]
            }
            edge_targets_resolved += len(edge_targets)
            payload = replace(
                candidate.payload,
                edges=tuple(
                    replace(
                        edge,
                        target_note_id=edge_targets.get(edge.edge_id)
                        or edge.target_note_id,
                    )
                    for edge in candidate.payload.edges
                ),
            )
            try:
                await self._repository.writes.upsert_note(payload)
            except ObsidianIndexWriteError as exc:
                await self._record_candidate_error(candidate, exc, diagnostics)
            else:
                indexed.append(replace(candidate, payload=payload))
        return indexed, edge_targets_resolved

    async def _reconcile_supersedes(
        self,
        indexed: Sequence[ContextReindexCandidate],
        diagnostics: _ReindexDiagnostics,
    ) -> int:
        """Mark superseded Contexts and count the fully reconciled notes."""
        reconciled = 0
        for candidate in indexed:
            superseded_context_id = supersedes_context_id(candidate.payload)
            if superseded_context_id is not None:
                try:
                    await self._mark_context_superseded(
                        superseded_context_id=superseded_context_id,
                        replacement_context_id=candidate.payload.note_id,
                    )
                except (OSError, ObsidianValidationError) as exc:
                    await self._record_candidate_error(candidate, exc, diagnostics)
                    continue
            reconciled += 1
        return reconciled

    async def _record_candidate_error(
        self,
        candidate: ContextReindexCandidate,
        error: OSError | ObsidianIndexWriteError | ObsidianValidationError,
        diagnostics: _ReindexDiagnostics,
    ) -> None:
        await self._index_diagnostics.record(
            relative_path=candidate.payload.relative_path,
            context_id=candidate.payload.note_id,
            error=error,
            errors=diagnostics.errors,
            details=diagnostics.details,
        )


def _resolve_existing_root(
    root_path: Callable[[ObsidianVaultConfig], Path],
    config: ObsidianVaultConfig,
) -> tuple[Path, bool]:
    """An unavailable mount provides no evidence of source deletion."""
    root = root_path(config)
    return root, root.exists()
