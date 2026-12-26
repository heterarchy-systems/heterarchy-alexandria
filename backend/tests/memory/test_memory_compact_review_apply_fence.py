"""CURRENT promotion review-receipt fence tests."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import anyio
import pytest
from dependency_injector import providers
from tests.config_test_data import (
    embedding_config_values,
    vault_config_values,
)
from tests.in_process_index_lock import create_test_index_maintenance_coordinator
from tests.memory.compact_source_fixture import CallbackCompactSourceReader
from tests.memory.context_services import temporary_database
from tests.memory.test_memory_compact_service import (
    _compact_body,
    _compact_note_path,
    _create,
    _service,
    _source_ref,
)

from app.memory.application.memory_compacts.lifecycle.memory_compact_candidate import (
    candidate_compact,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_signature import (
    compact_state_hash,
    reviewed_compact_hash,
)
from app.memory.application.memory_compacts.review.memory_compact_review import (
    review_memory_compact,
)
from app.memory.application.memory_compacts.review.memory_compact_review_contracts import (
    MemoryCompactSourceObservation,
)
from app.memory.containers import MemoryContainer
from app.memory.domain.entities.memory_compact import MemoryCompactSourceRef
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.memory.domain.repositories.memory_compacts.memory_compact_repository_contracts import (
    MemoryCompactSourceRefCreate,
)
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.obsidian.infrastructure.markdown import atomic_markdown_write
from app.platform.config.memory_config import EmbeddingConfig
from app.platform.config.vault_config import VaultConfig
from app.shared.exceptions.memory_compact_exceptions import (
    MemoryCompactReviewConflictError,
)


def test_reviewed_hash_binds_body_and_review_outcome(tmp_path: Path) -> None:
    """Different bodies or review outcomes produce different receipt hashes."""

    async def scenario() -> tuple[str, str, str]:
        service = _service(tmp_path / "vault")
        compact = await service.create(_create(MemoryCompactStatus.DRAFT))
        loaded = await service.get(compact.id)
        review = await service.review(compact.id)
        base = reviewed_compact_hash(
            loaded,
            verdict=review.verdict.value,
            total_score=review.total_score,
            max_score=review.max_score,
        )
        same = reviewed_compact_hash(
            loaded,
            verdict=review.verdict.value,
            total_score=review.total_score,
            max_score=review.max_score,
        )
        drifted_body = reviewed_compact_hash(
            replace(loaded, markdown_body=_compact_body() + "drift\n"),
            verdict=review.verdict.value,
            total_score=review.total_score,
            max_score=review.max_score,
        )
        return base, same, drifted_body

    base, same, drifted_body = anyio.run(scenario)

    assert base == same
    assert base != drifted_body


def test_semantic_draft_edit_invalidates_review_and_persists_the_final_body_seal(
    tmp_path: Path,
) -> None:
    from app.memory.interface.schemas.memory_compact.memory_compact_schema import (
        MemoryCompactResponse,
    )

    async def scenario():
        service = _service(tmp_path / "vault")
        previous = await service.create(_create(MemoryCompactStatus.CURRENT))
        draft = await service.create(
            replace(
                _create(MemoryCompactStatus.DRAFT),
                markdown_body=_compact_body() + "\nProject draft facts.\n",
            )
        )
        loaded = await service.get(draft.id)
        reviewed = await service.review(draft.id)
        assert reviewed.review_hash
        edited = await service.edit_draft(
            draft.id,
            _compact_body() + "\nFinal project-specific facts.\n",
            compact_state_hash(loaded),
        )
        assert edited.review_receipt_hash is edited.reviewed_body_hash is None
        with pytest.raises(MemoryCompactReviewConflictError):
            await service.mark_current(
                draft.id, expected_review_hash=reviewed.review_hash
            )
        assert (await service.current(previous.project)).id == previous.id
        current_review = await service.review(draft.id)
        promoted = await service.mark_current(
            draft.id, expected_review_hash=current_review.review_hash
        )
        persisted = await service.get(promoted.id)
        response = MemoryCompactResponse.from_entity(
            persisted, warnings=None, rag_gate=None
        )
        assert response.review_attestation_status == "VERIFIED"
        assert response.reviewed_body_hash == response.current_body_hash
        assert response.review_receipt_hash == current_review.review_hash
        with pytest.raises(MemoryCompactReviewConflictError):
            await service.edit_draft(
                draft.id, "wrong current mutation", compact_state_hash(persisted)
            )

    anyio.run(scenario)


def test_identical_draft_never_deduplicates_into_current(tmp_path: Path) -> None:
    """Draft-only refresh remains editable even when its body matches CURRENT."""

    async def scenario():
        service = _service(tmp_path / "vault")
        current = await service.create(_create(MemoryCompactStatus.CURRENT))
        draft = await service.create(_create(MemoryCompactStatus.DRAFT))
        assert draft.status is MemoryCompactStatus.DRAFT
        assert draft.id != current.id
        assert (await service.current(current.project)).id == current.id
        repeated = await service.create(_create(MemoryCompactStatus.DRAFT))
        assert repeated.id == draft.id
        assert repeated.deduplicated

    anyio.run(scenario)


def test_mark_current_rejects_drifted_receipt_and_keeps_previous_current(
    tmp_path: Path,
) -> None:
    """A stale receipt is refused and the previous CURRENT stays in place."""

    async def scenario() -> tuple[str, str]:
        service = _service(tmp_path / "vault")
        previous = await service.create(_create(MemoryCompactStatus.CURRENT))
        draft_payload = _create(MemoryCompactStatus.DRAFT)
        draft_payload = replace(
            draft_payload,
            markdown_body=draft_payload.markdown_body
            + "\n## Next Actions\n- Agent semantic edit draft line.\n",
        )
        draft = await service.create(draft_payload)
        review = await service.review(draft.id)
        receipt = review.review_hash
        note_path = _compact_note_path(tmp_path / "vault", draft.id)
        note_path.write_text(
            note_path.read_text(encoding="utf-8")
            + "Agent semantic edit after review.\n",
            encoding="utf-8",
        )
        try:
            await service.mark_current(draft.id, expected_review_hash=receipt)
            raised = "no-error"
        except MemoryCompactReviewConflictError:
            raised = "conflict"
        still_current = await service.get(previous.id)
        draft_after = await service.get(draft.id)
        return raised, (still_current.status.value, draft_after.status.value)

    raised, states = anyio.run(scenario)

    assert raised == "conflict"
    assert states == ("CURRENT", "DRAFT")


def test_review_receipt_binds_project_coverage_and_source_identity(
    tmp_path: Path,
) -> None:
    """A review receipt must cover all promotion-relevant compact state."""

    async def scenario() -> tuple[str, str, str, str]:
        service = _service(tmp_path / "vault")
        compact = await service.create(_create(MemoryCompactStatus.DRAFT))
        review = await service.review(compact.id)
        loaded = await service.get(compact.id)
        base = reviewed_compact_hash(
            loaded,
            verdict=review.verdict.value,
            total_score=review.total_score,
            max_score=review.max_score,
        )
        project_drift = reviewed_compact_hash(
            replace(loaded, project="another-project"),
            verdict=review.verdict.value,
            total_score=review.total_score,
            max_score=review.max_score,
        )
        coverage_drift = reviewed_compact_hash(
            replace(loaded, covered_to=loaded.covered_to.replace(day=11)),
            verdict=review.verdict.value,
            total_score=review.total_score,
            max_score=review.max_score,
        )
        source_drift = reviewed_compact_hash(
            replace(
                loaded,
                source_refs=(replace(loaded.source_refs[0], source_hash="changed"),),
            ),
            verdict=review.verdict.value,
            total_score=review.total_score,
            max_score=review.max_score,
        )
        return base, project_drift, coverage_drift, source_drift

    base, project_drift, coverage_drift, source_drift = anyio.run(scenario)

    assert len({base, project_drift, coverage_drift, source_drift}) == 4


def test_review_uses_authoritative_source_reader_over_client_observation(
    tmp_path: Path,
) -> None:
    """Caller-provided source hashes cannot replace an owning source reader."""

    async def source_reader(
        source_ref: MemoryCompactSourceRef,
    ):
        return MemoryCompactSourceObservation(
            source_id=source_ref.source_id,
            detail_path=source_ref.detail_path,
            current_source_hash="canonical-hash",
            unavailable_reason=None,
            source_revision=None,
            source_scope=None,
            source_visibility=None,
        )

    async def scenario() -> tuple[str, str]:
        repository = ObsidianMemoryCompactRepository(
            vault_path=tmp_path / "vault",
            relative_dir="Alexandria/Memory Compacts",
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
        )
        service = MemoryCompactService(
            repository=repository,
            source_reader=CallbackCompactSourceReader(source_reader),
        )
        payload = replace(
            _create(MemoryCompactStatus.DRAFT),
            source_refs=(_source_ref(source_hash="canonical-hash"),),
        )
        compact = await service.create(payload)
        review = await service.review(compact.id)
        return review.verdict.value, review.review_hash

    verdict, review_hash = anyio.run(scenario)

    assert verdict == "pass"
    assert len(review_hash) == 64


def test_unavailable_authoritative_source_blocks_review_without_fake_hash(
    tmp_path: Path,
) -> None:
    """An unreadable source is explicit review evidence, never a fake hash."""

    async def source_reader(
        source_ref: MemoryCompactSourceRef,
    ) -> MemoryCompactSourceObservation:
        raise LookupError("source not available")

    async def scenario() -> tuple[str, tuple[str, ...]]:
        service = MemoryCompactService(
            repository=ObsidianMemoryCompactRepository(
                vault_path=tmp_path / "vault",
                relative_dir="Alexandria/Memory Compacts",
                index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            ),
            source_reader=CallbackCompactSourceReader(source_reader),
        )
        compact = await service.create(_create(MemoryCompactStatus.DRAFT))
        review = await service.review(compact.id)
        return review.verdict.value, review.stale_reasons

    verdict, stale_reasons = anyio.run(scenario)

    assert verdict == "blocked"
    assert stale_reasons == ("source_unavailable",)


def test_fixture_unknown_source_is_unavailable_and_blocks_review(
    tmp_path: Path,
) -> None:
    """Unknown fixture identities cannot silently become synthetic evidence."""

    async def scenario() -> tuple[str, tuple[str, ...]]:
        service = _service(tmp_path / "vault")
        compact = await service.create(
            replace(
                _create(MemoryCompactStatus.DRAFT),
                source_refs=(_source_ref("fixture-source-not-registered"),),
            )
        )
        review = await service.review(compact.id)
        return review.verdict.value, review.stale_reasons

    verdict, stale_reasons = anyio.run(scenario)

    assert verdict == "blocked"
    assert stale_reasons == ("source_unavailable",)


def test_legacy_current_create_is_reviewed_by_authoritative_source_reader(
    tmp_path: Path,
) -> None:
    """Legacy direct CURRENT creation still passes through the source fence."""

    async def source_reader(
        source_ref: MemoryCompactSourceRef,
    ) -> MemoryCompactSourceObservation:
        return MemoryCompactSourceObservation(
            source_id=source_ref.source_id,
            detail_path=source_ref.detail_path,
            current_source_hash="changed",
            unavailable_reason=None,
            source_revision=None,
            source_scope=None,
            source_visibility=None,
        )

    async def scenario() -> str:
        service = MemoryCompactService(
            repository=ObsidianMemoryCompactRepository(
                vault_path=tmp_path / "vault",
                relative_dir="Alexandria/Memory Compacts",
                index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            ),
            source_reader=CallbackCompactSourceReader(source_reader),
        )
        try:
            await service.create(
                replace(
                    _create(MemoryCompactStatus.CURRENT),
                    source_refs=(_source_ref(source_hash="admitted"),),
                )
            )
        except Exception as exc:
            return type(exc).__name__
        return "no-error"

    assert anyio.run(scenario) == "MemoryCompactValidationError"


def test_promotion_source_drift_is_rejected_under_authoritative_reader(
    tmp_path: Path,
) -> None:
    """A source change after review invalidates the promotion receipt."""
    current_hash = "canonical-before"

    async def source_reader(
        source_ref: MemoryCompactSourceRef,
    ) -> MemoryCompactSourceObservation:
        return MemoryCompactSourceObservation(
            source_id=source_ref.source_id,
            detail_path=source_ref.detail_path,
            current_source_hash=current_hash,
            unavailable_reason=None,
            source_revision=None,
            source_scope=None,
            source_visibility=None,
        )

    async def scenario() -> tuple[str, str, str]:
        nonlocal current_hash
        service = MemoryCompactService(
            repository=ObsidianMemoryCompactRepository(
                vault_path=tmp_path / "vault",
                relative_dir="Alexandria/Memory Compacts",
                index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            ),
            source_reader=CallbackCompactSourceReader(source_reader),
        )
        previous = await service.create(_create(MemoryCompactStatus.CURRENT))
        draft = await service.create(
            replace(
                _create(MemoryCompactStatus.DRAFT),
                source_refs=(_source_ref(source_hash="canonical-before"),),
            )
        )
        review = await service.review(draft.id)
        current_hash = "canonical-after"
        try:
            await service.mark_current(
                draft.id,
                expected_review_hash=review.review_hash,
            )
        except MemoryCompactReviewConflictError as exc:
            error = str(exc)
        else:
            error = "no-error"
        return (
            error,
            (await service.get(previous.id)).status.value,
            (await service.get(draft.id)).status.value,
        )

    error, previous_status, draft_status = anyio.run(scenario)

    assert "review" in error.lower() or "source" in error.lower()
    assert previous_status == "CURRENT"
    assert draft_status == "DRAFT"


def test_promotion_failure_restores_previous_current_and_draft(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed multi-file promotion restores the exact prior lifecycle state."""

    async def scenario() -> tuple[str, str, str]:
        service = _service(tmp_path / "vault")
        previous = await service.create(_create(MemoryCompactStatus.CURRENT))
        draft = await service.create(
            replace(
                _create(MemoryCompactStatus.DRAFT),
                markdown_body=_compact_body() + "\n- failure candidate.\n",
            )
        )
        review = await service.review(draft.id)
        repository = service._repository
        original_write = repository._store.write
        write_count = 0

        def fail_during_supersede(compact) -> None:
            nonlocal write_count
            write_count += 1
            if write_count == 2:
                raise OSError("simulated supersede failure")
            original_write(compact)

        monkeypatch.setattr(repository._store, "write", fail_during_supersede)
        try:
            await service.mark_current(
                draft.id,
                expected_review_hash=review.review_hash,
            )
        except OSError as exc:
            error = str(exc)
        else:
            error = "no-error"
        return (
            error,
            (await service.get(previous.id)).status.value,
            (await service.get(draft.id)).status.value,
        )

    error, previous_status, draft_status = anyio.run(scenario)

    assert error == "simulated supersede failure"
    assert previous_status == "CURRENT"
    assert draft_status == "DRAFT"


def test_promotion_rollback_restores_every_note_when_directory_sync_keeps_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unconfirmed restore write must not leave the remaining notes unrestored."""

    async def scenario() -> tuple[MemoryCompactStatus, MemoryCompactStatus]:
        service = _service(tmp_path / "vault")
        previous = await service.create(_create(MemoryCompactStatus.CURRENT))
        draft = await service.create(
            replace(
                _create(MemoryCompactStatus.DRAFT),
                markdown_body=_compact_body() + "\n- unsynced candidate.\n",
            )
        )
        review = await service.review(draft.id)
        sync_directory = atomic_markdown_write.sync_directory
        synced: list[Path] = []

        def sync_only_the_promoted_note(path: Path) -> None:
            synced.append(path)
            if len(synced) > 1:
                raise OSError("synthetic directory fsync failure")
            sync_directory(path)

        with monkeypatch.context() as patcher:
            patcher.setattr(
                atomic_markdown_write, "sync_directory", sync_only_the_promoted_note
            )
            with pytest.raises(MemoryCompactReviewConflictError):
                await service.mark_current(
                    draft.id, expected_review_hash=review.review_hash
                )
        return (
            (await service.get(previous.id)).status,
            (await service.get(draft.id)).status,
        )

    assert anyio.run(scenario) == (
        MemoryCompactStatus.CURRENT,
        MemoryCompactStatus.DRAFT,
    )


def test_concurrent_promotions_leave_one_current_per_project(tmp_path: Path) -> None:
    """Concurrent reviewed promotions serialize through the existing file lock."""

    async def scenario() -> int:
        vault = tmp_path / "vault"
        first_service = _service(vault)
        second_service = _service(vault)
        first = await first_service.create(_create(MemoryCompactStatus.DRAFT))
        second = await second_service.create(
            replace(
                _create(MemoryCompactStatus.DRAFT),
                markdown_body=_compact_body() + "\n- second candidate.\n",
            )
        )
        first_review = await first_service.review(first.id)
        second_review = await second_service.review(second.id)

        async def promote_first() -> None:
            await first_service.mark_current(
                first.id,
                expected_review_hash=first_review.review_hash,
            )

        async def promote_second() -> None:
            await second_service.mark_current(
                second.id,
                expected_review_hash=second_review.review_hash,
            )

        async with anyio.create_task_group() as task_group:
            task_group.start_soon(promote_first)
            task_group.start_soon(promote_second)
        _current, total = await first_service.list_compacts(
            project="heterarchy-alexandria",
            status=MemoryCompactStatus.CURRENT,
            covered_after=None,
            covered_before=None,
        )
        return total

    assert anyio.run(scenario) == 1


def test_composed_compact_review_can_read_another_compact(tmp_path: Path) -> None:
    """A review and concurrent reads complete when a source is another compact."""

    async def scenario() -> None:
        async with (
            temporary_database() as database,
            database.request_session() as session,
        ):
            container = MemoryContainer(
                db_session=session,
                embedding_config=EmbeddingConfig(
                    _env_file=None, **embedding_config_values()
                ),
                vault_config=VaultConfig(
                    _env_file=None,
                    **vault_config_values(
                        obsidian_vault_path=str(tmp_path),
                        memory_compact_note_dir="Memory Compacts",
                    ),
                ),
                index_maintenance_coordinator=(
                    create_test_index_maintenance_coordinator()
                ),
            )
            from tests.memory.obsidian_context_seed import seed_obsidian_context
            from tests.operations.test_memory_steward_compact_service import (
                _StubContextReadiness,
            )

            container.context_maintenance_service.override(
                providers.Object(_StubContextReadiness())
            )
            service = container.memory_compact_service()
            source = await service.create(
                replace(
                    _create(MemoryCompactStatus.CURRENT),
                    source_refs=(
                        MemoryCompactSourceRefCreate(
                            source_type="memory_steward_readiness",
                            source_id="readiness",
                            title="Context source",
                            detail_path="/operations/memory-steward/readiness",
                            source_hash=None,
                        ),
                    ),
                )
            )
            candidate = await service.create(
                replace(
                    _create(MemoryCompactStatus.DRAFT),
                    markdown_body=source.markdown_body + "\nFollow-up evidence.\n",
                    source_refs=(
                        MemoryCompactSourceRefCreate(
                            source_type="memory_compact",
                            source_id=source.id,
                            title="Previous compact",
                            detail_path=f"/memory/compacts/{source.id}",
                            source_hash=sha256(
                                source.markdown_body.encode()
                            ).hexdigest(),
                        ),
                    ),
                )
            )
            with anyio.fail_after(2):
                review = await service.review(candidate.id)
                assert not review.missing_refs
                assert not review.stale_reasons
                async with anyio.create_task_group() as group:
                    group.start_soon(service.review, candidate.id)
                    group.start_soon(
                        container.memory_compact_service().list_compacts,
                        None,
                        None,
                        None,
                        None,
                    )
            assert len(list(tmp_path.rglob("*.md"))) == 2
            await seed_obsidian_context(
                session,
                tmp_path,
                note_id="future",
                title="Unpublished",
                body="Unreleased content.",
                project=source.project,
                extra_frontmatter={"available_at": "2099-01-01T00:00:00Z"},
            )
            future = await service.create(
                replace(
                    _create(MemoryCompactStatus.DRAFT),
                    source_refs=(
                        MemoryCompactSourceRefCreate(
                            source_type="obsidian",
                            source_id="future",
                            title="Context source",
                            detail_path="/obsidian/notes/future",
                            source_hash=None,
                        ),
                    ),
                )
            )
            assert (await service.review(future.id)).stale_reasons == (
                "source_unavailable",
            )

    anyio.run(scenario)


@pytest.mark.parametrize(
    ("body", "expected_score", "expected_reasons"),
    [
        pytest.param(
            "# Project compact\n\n## Current State\n\n"
            "### Runtime\n\n#### Verification\n- Runtime checks are complete.\n",
            2,
            (),
            id="nested-body-belongs-to-parent",
        ),
        pytest.param(
            "## Current State\n\n### Verified runtime and index state\n",
            0,
            ("current_state_missing",),
            id="empty-child-heading-is-not-body",
        ),
        pytest.param(
            "## Current State\n\n### Runtime\n\n"
            "## Next Actions\n- Continue the bounded repair.\n",
            0,
            ("current_state_missing",),
            id="peer-heading-ends-section",
        ),
        pytest.param(
            "## Current State\n\n### Runtime\n\n"
            "# Next Actions\n- Continue the bounded repair.\n",
            0,
            ("current_state_missing",),
            id="ancestor-heading-ends-section",
        ),
    ],
)
def test_review_respects_nested_section_boundaries(
    body: str,
    expected_score: int,
    expected_reasons: tuple[str, ...],
) -> None:
    """Only actual body inside the Current State subtree satisfies its rubric."""
    compact = candidate_compact(
        replace(_create(MemoryCompactStatus.DRAFT), markdown_body=body)
    )

    review = review_memory_compact(compact)
    score = next(item for item in review.scores if item.code == "current_state")

    assert score.score == expected_score
    assert score.reasons == expected_reasons
