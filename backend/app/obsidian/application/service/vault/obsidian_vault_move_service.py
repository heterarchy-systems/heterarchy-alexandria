"""Safe Obsidian vault move planning, application, and reporting."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Protocol

from app.obsidian.application.service.vault.obsidian_vault_move_report import (
    ensure_vault_move_report_available,
    vault_move_report_paths,
    write_vault_move_report,
)
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSearchQuery,
    ObsidianVaultMoveApplyRequest,
    ObsidianVaultMovePlanRequest,
    ObsidianVaultMoveRequest,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianReindexResult,
    ObsidianSearchHit,
    ObsidianVaultMoveApplied,
    ObsidianVaultMoveCandidate,
    ObsidianVaultMovePlan,
    ObsidianVaultMoveReport,
    ObsidianVaultMoveSkip,
    ObsidianVaultMoveVerification,
)
from app.obsidian.infrastructure.markdown.atomic_markdown_write import (
    create_directory_durably,
    sync_directory,
)
from app.obsidian.infrastructure.markdown.paths import NOTE_SUFFIX, resolve_note_path
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.infrastructure.critical_task import run_critical_sync


# protocol-contract: structural-seam
class ObsidianVaultSearchHook(Protocol):
    """Search capability used to verify an applied move batch."""

    async def __call__(
        self,
        query: ObsidianSearchQuery,
        refresh: bool = True,
    ) -> list[ObsidianSearchHit]:
        """Search indexed notes."""


class ObsidianVaultMoveService:
    """Plan and apply non-destructive vault moves with durable reports."""

    def __init__(
        self,
        vault_config_store: ObsidianVaultConfigStore,
        reindex: Callable[[], Awaitable[ObsidianReindexResult]],
        search: ObsidianVaultSearchHook,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
        on_chunks_mutated: Callable[[], Awaitable[None]],
    ) -> None:
        """Create the move service.

        Args:
            search: Callback that verifies indexed search after moves.
            index_maintenance_coordinator: Required shared source mutation ownership.
            on_chunks_mutated: Required hook invoked after chunk mutations.
        """
        self._vault_config_store = vault_config_store
        self._reindex = reindex
        self._search = search
        self._index_maintenance_coordinator = index_maintenance_coordinator
        self._on_chunks_mutated = on_chunks_mutated

    async def plan(
        self,
        request: ObsidianVaultMovePlanRequest,
    ) -> ObsidianVaultMovePlan:
        """Build a dry-run move plan without mutating the vault."""
        vault_path = self._vault_config_store.current().vault_path
        moves: list[ObsidianVaultMoveCandidate] = []
        skipped: list[ObsidianVaultMoveSkip] = []
        for move in request.moves:
            issue = _move_safety_issue(vault_path=vault_path, move=move)
            if issue is not None:
                skipped.append(issue)
                continue
            moves.append(
                ObsidianVaultMoveCandidate(
                    source_path=move.source_path,
                    destination_path=move.destination_path,
                    reason=move.reason,
                )
            )
        status = "ready" if moves and not skipped else "blocked" if skipped else "empty"
        return ObsidianVaultMovePlan(
            status=status,
            hard_delete_performed=False,
            moves=tuple(moves),
            skipped=tuple(skipped),
            ambiguous=(),
        )

    async def apply(
        self,
        request: ObsidianVaultMoveApplyRequest,
    ) -> ObsidianVaultMoveReport:
        """Safely apply a move plan, reindex, verify, and write reports."""
        config = self._vault_config_store.current()
        report_paths = vault_move_report_paths(
            vault_path=config.vault_path,
            alexandria_root=config.alexandria_root,
            request=request,
        )
        ensure_vault_move_report_available(report_paths)
        reindex_status = "skipped"
        async with self._index_maintenance_coordinator.operation(
            "obsidian_vault_move", wait=True
        ):
            plan = await self.plan(ObsidianVaultMovePlanRequest(moves=request.moves))
            skipped = list(plan.skipped)
            applicable_moves = _applicable_vault_moves(
                vault_path=config.vault_path,
                moves=plan.moves,
                skipped=skipped,
            )
            try:
                moved, blocked = await run_critical_sync(
                    partial(_move_notes_durably, config.vault_path, applicable_moves)
                )
            except OSError:
                # Some notes may already have their new path, so the index must follow.
                if request.reindex:
                    await self._reindex()
                    await self._on_chunks_mutated()
                raise
            skipped.extend(blocked)
            if request.reindex:
                result = await self._reindex()
                reindex_status = "succeeded" if not result.errors else "failed"
        source_roots = {
            resolve_note_path(config.vault_path, move.source_path).parent
            for move in moved
        }
        verification_hits = 0
        if request.reindex and request.verification_query is not None:
            hits = await self._search(
                ObsidianSearchQuery(
                    query=request.verification_query,
                    limit=10,
                    alexandria_type=None,
                    project=None,
                ),
                refresh=False,
            )
            verification_hits = len(hits)
        if moved:
            await self._on_chunks_mutated()
        verification = ObsidianVaultMoveVerification(
            source_root_loose_notes_remaining=_loose_note_count(source_roots),
            reindex_status=reindex_status,
            verification_hits=verification_hits,
        )
        status = (
            "succeeded" if moved and not skipped else "partial" if moved else "failed"
        )
        report_markdown_path, report_json_path = await run_critical_sync(
            partial(
                write_vault_move_report,
                report_paths=report_paths,
                status=status,
                moved=moved,
                skipped=tuple(skipped),
                verification=verification,
            )
        )
        return ObsidianVaultMoveReport(
            status=status,
            hard_delete_performed=False,
            moved=moved,
            skipped=tuple(skipped),
            ambiguous=tuple(plan.ambiguous),
            verification=verification,
            report_markdown_path=report_markdown_path,
            report_json_path=report_json_path,
        )


def _move_notes_durably(
    vault_path: Path, moves: Sequence[ObsidianVaultMoveCandidate]
) -> tuple[tuple[ObsidianVaultMoveApplied, ...], tuple[ObsidianVaultMoveSkip, ...]]:
    """Rename notes, then sync the new names before the old names disappear.

    Returns:
        Moves that were renamed, and moves blocked by the vault as it is now.
    """
    moved: list[ObsidianVaultMoveApplied] = []
    blocked: list[ObsidianVaultMoveSkip] = []
    source_directories: set[Path] = set()
    destination_directories: set[Path] = set()
    for move in moves:
        # Only a check right before the rename sees earlier moves of this batch.
        issue = _move_safety_issue(vault_path=vault_path, move=_move_request(move))
        if issue is not None:
            blocked.append(issue)
            continue
        source = resolve_note_path(vault_path, move.source_path)
        destination = resolve_note_path(vault_path, move.destination_path)
        create_directory_durably(destination.parent)
        source.replace(destination)
        moved.append(
            ObsidianVaultMoveApplied(
                source_path=move.source_path,
                destination_path=move.destination_path,
                reason=move.reason,
            )
        )
        source_directories.add(source.parent)
        destination_directories.add(destination.parent)
    for directory in (*destination_directories, *source_directories):
        sync_directory(directory)
    return tuple(moved), tuple(blocked)


def _move_request(move: ObsidianVaultMoveCandidate) -> ObsidianVaultMoveRequest:
    return ObsidianVaultMoveRequest(
        source_path=move.source_path,
        destination_path=move.destination_path,
        reason=move.reason,
    )


def _move_safety_issue(
    vault_path: Path,
    move: ObsidianVaultMoveRequest,
) -> ObsidianVaultMoveSkip | None:
    source = resolve_note_path(vault_path, move.source_path)
    destination = resolve_note_path(vault_path, move.destination_path)
    reason = move.reason.strip()
    if not reason:
        return _move_skip(move, "reason_required")
    if source == destination:
        return _move_skip(move, "source_equals_destination")
    if source.suffix != NOTE_SUFFIX or destination.suffix != NOTE_SUFFIX:
        return _move_skip(move, "only_markdown_notes_can_be_moved")
    if not source.exists():
        return _move_skip(move, "source_missing")
    if not source.is_file():
        return _move_skip(move, "source_not_file")
    if destination.exists():
        return _move_skip(move, "destination_exists")
    return None


def _applicable_vault_moves(
    vault_path: Path,
    moves: Sequence[ObsidianVaultMoveCandidate],
    skipped: list[ObsidianVaultMoveSkip],
) -> list[ObsidianVaultMoveCandidate]:
    applicable: list[ObsidianVaultMoveCandidate] = []
    seen_sources: set[Path] = set()
    seen_destinations: set[Path] = set()
    for move in moves:
        source = resolve_note_path(vault_path, move.source_path)
        destination = resolve_note_path(vault_path, move.destination_path)
        if source in seen_sources:
            skipped.append(_move_skip(_move_request(move), "duplicate_source"))
            continue
        if destination in seen_destinations:
            skipped.append(_move_skip(_move_request(move), "duplicate_destination"))
            continue
        seen_sources.add(source)
        seen_destinations.add(destination)
        applicable.append(move)
    return applicable


def _move_skip(
    move: ObsidianVaultMoveRequest,
    reason: str,
) -> ObsidianVaultMoveSkip:
    return ObsidianVaultMoveSkip(
        source_path=move.source_path,
        destination_path=move.destination_path,
        reason=reason,
    )


def _loose_note_count(paths: set[Path]) -> int:
    return sum(
        1
        for path in paths
        if path.exists()
        for child in path.iterdir()
        if child.is_file() and child.suffix == NOTE_SUFFIX
    )
