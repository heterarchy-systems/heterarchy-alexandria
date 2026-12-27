"""Focused fail-closed boundary tests for eliminated None/Option abuse."""

from __future__ import annotations

from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tests.config_test_data import app_config_values
from tests.contract_builder import build

from app.main import app as default_app
from app.mcp_server.local_oauth.contracts import PairingCodeHashProof
from app.obsidian.application.notes.writing.obsidian_note_persistence import (
    validate_expected_source_state,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.platform.config.app_config import AppConfig
from app.shared.exceptions.obsidian_exceptions import ObsidianWriteConflictError


def test_mark_current_http_rejects_missing_expected_review_hash() -> None:
    """POST /memory/compacts/{id}/mark-current fails closed without a review hash."""
    with TestClient(
        default_app, base_url="http://localhost", raise_server_exceptions=False
    ) as client:
        response = client.post("/memory/compacts/cmp-missing-hash/mark-current")
        empty_json = client.post(
            "/memory/compacts/cmp-missing-hash/mark-current", json={}
        )

    assert response.status_code == 422
    assert empty_json.status_code == 422


def test_app_config_requires_secret_encryption_key_outside_local() -> None:
    """Non-local AppConfig fails at load time when secret_encryption_key is missing."""
    for env in ("stage", "prod"):
        with pytest.raises(ValidationError, match="SERVICE_SECRET_ENCRYPTION_KEY"):
            AppConfig(
                _env_file=None,
                **app_config_values(app_env=env, secret_encryption_key=None),
            )


def test_validate_expected_source_state_checks_unindexed_disk_hash(
    tmp_path: Path,
) -> None:
    """CAS verification still rejects disk drift when indexed_note is None."""
    relative_path = "Alexandria/Notes/unindexed.md"
    target = tmp_path / relative_path
    target.parent.mkdir(parents=True)
    target.write_text("# drifted disk bytes\n", encoding="utf-8")
    payload = build(
        ObsidianSaveNote,
        title="Unindexed",
        body="# body",
        alexandria_type=AlexandriaNoteType.JOB_PLAN,
        relative_path=relative_path,
        expected_content_hash="0" * 64,
    )

    with pytest.raises(ObsidianWriteConflictError, match="unindexed source on disk"):
        anyio.run(
            validate_expected_source_state,
            payload,
            None,
            relative_path,
            tmp_path,
            "Alexandria",
        )


def test_pairing_code_hash_proof_rejects_non_sha256_values() -> None:
    """PairingCodeHashProof enforces a 64-character lowercase SHA-256 hex digest."""
    for invalid in ("", "fresh-pairing-hash", "A" * 64, "z" * 64, "0" * 63):
        with pytest.raises(ValueError, match="SHA-256"):
            PairingCodeHashProof(code_hash=invalid)


def test_spoofed_testserver_host_is_rejected_on_local_routes() -> None:
    """Removing 'testserver' from LOCAL_HOSTS blocks spoofed Host headers."""
    with TestClient(
        default_app, base_url="http://testserver", raise_server_exceptions=False
    ) as client:
        response = client.get("/connect/mcp")

    assert response.status_code == 403
