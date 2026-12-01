"""Backup-first repair of recomputable Obsidian index errors."""

from __future__ import annotations

import os
from pathlib import Path

import anyio

from app.obsidian.application.notes.frontmatter.obsidian_context_frontmatter_mapper import (
    context_content_hash,
)
from app.platform.composition.obsidian import ObsidianRuntime, create_obsidian_runtime
from app.obsidian.infrastructure.models import (
    obsidian_index_models as _obsidian_index_models,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError
from app.shared.infrastructure.database import Database

_OBSIDIAN_MODELS_LOADED = _obsidian_index_models


def _database_url() -> str:
    return os.environ["DATABASE_URL"]


def _write(path: Path, text: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path.read_bytes()


def test_index_error_repair_is_hash_locked_and_backup_first(
    tmp_path: Path,
) -> None:
    """Content-hash repair rejects drift, backs up first, and clears the error."""

    async def scenario() -> tuple[
        int,
        tuple[str, ...],
        dict[str, bytes],
        dict[str, str],
        tuple[str, ...],
        bool,
        bool,
    ]:
        vault = tmp_path / "vault"
        root = vault / "Alexandria"
        sources = {
            "Alexandria/Contexts/Projects/Invalid Content Hash.md": _write(
                root / "Contexts/Projects/Invalid Content Hash.md",
                "---\n"
                "id: invalid_content_hash\n"
                "alexandria_type: context\n"
                "title: Invalid Content Hash\n"
                "scope: PROJECT\n"
                "project: heterarchy-alexandria\n"
                "status: active\n"
                "content_hash: " + ("0" * 64) + "\n"
                "---\n\n# Invalid Content Hash\n\nCanonical body.\n",
            ),
        }
        database = Database(
            database_url=_database_url(),
            create_schema=True,
        )
        await database.initialize()
        session = database.session()
        service = create_obsidian_runtime(
            repository=create_obsidian_index_repositories(session=session),
            vault_path=str(vault),
            alexandria_root="Alexandria",
        )
        try:
            initial = await service.vault.reindex()
            plan = await service.index_errors.plan()
            unchanged = all(
                (vault / path).read_bytes() == raw for path, raw in sources.items()
            )

            drift_path = vault / "Alexandria/Contexts/Projects/Invalid Content Hash.md"
            drift_path.write_text(
                drift_path.read_text(encoding="utf-8") + "\nDrift\n",
                encoding="utf-8",
            )
            drift_rejected = False
            try:
                await service.index_errors.apply(expected_plan_hash=plan.plan_hash)
            except ObsidianValidationError:
                drift_rejected = True

            current_sources = {path: (vault / path).read_bytes() for path in sources}
            current_plan = await service.index_errors.plan()
            report = await service.index_errors.apply(
                expected_plan_hash=current_plan.plan_hash
            )
            second_reindex = await service.vault.reindex()
            repaired_path = "Alexandria/Contexts/Projects/Invalid Content Hash.md"
            backup_matches = (
                vault / report.backup_root / f"{repaired_path}.original"
            ).read_bytes() == current_sources[repaired_path]
            repaired = {"content_hash": drift_path.read_text(encoding="utf-8")}
            reports_exist = (vault / report.report_markdown_path).is_file() and (
                vault / report.report_json_path
            ).is_file()
            return (
                initial.files_indexed,
                tuple(item.error_code.value for item in initial.error_details),
                sources,
                repaired,
                tuple(item.error_code.value for item in second_reindex.error_details),
                unchanged and drift_rejected,
                backup_matches and reports_exist,
            )
        finally:
            await session.close()
            await database.shutdown()

    (
        files_indexed,
        error_codes,
        _sources,
        repaired,
        residual_errors,
        safety_checks,
        evidence_checks,
    ) = anyio.run(scenario)

    assert files_indexed == 0
    assert error_codes == ("INVALID_CONTENT_HASH",)
    assert safety_checks is True
    assert evidence_checks is True
    assert residual_errors == ()
    expected_content_hash = context_content_hash(
        "# Invalid Content Hash\n\nCanonical body.\n\nDrift\n"
    )
    assert f"content_hash: {expected_content_hash}" in repaired["content_hash"]
