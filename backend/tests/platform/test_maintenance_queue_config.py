"""PostgreSQL maintenance queue settings contracts."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.config_test_data import (
    config_environment_values,
    maintenance_queue_config_values,
    set_config_environment,
)

from app.platform.config.maintenance_config import MaintenanceQueueConfig


def test_queue_settings_provide_safe_defaults_without_env_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MaintenanceQueueConfig loads cleanly with defaults when no env file is present."""
    monkeypatch.setattr(os, "environ", {})
    config = MaintenanceQueueConfig(_env_file=None)

    assert config.queue_enabled is True
    assert config.worker_concurrency == 1
    assert config.batch_limit == 250
    assert config.max_attempts == 3
    assert config.lease_seconds == 120.0
    assert config.retry_delay_seconds == 15.0
    assert config.embedding_threads == 2
    assert MaintenanceQueueConfig.model_config["frozen"] is True
    assert MaintenanceQueueConfig.model_config["validate_default"] is True


def test_queue_settings_validate_bounds() -> None:
    """Explicit queue settings enforce bounded operational limits."""
    config = MaintenanceQueueConfig(
        _env_file=None,
        **maintenance_queue_config_values(),
    )
    assert config.queue_enabled is True
    assert config.worker_concurrency == 1
    assert config.max_attempts == 3

    with pytest.raises(ValidationError):
        MaintenanceQueueConfig(
            _env_file=None,
            **maintenance_queue_config_values(worker_concurrency=5),
        )
    with pytest.raises(ValidationError):
        MaintenanceQueueConfig(
            _env_file=None,
            **maintenance_queue_config_values(lease_seconds=0.0),
        )


def test_queue_settings_accept_service_environment_and_embedding_thread_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SERVICE_ environment variables and SERVICE_RAG_MAINTENANCE_EMBEDDING_THREADS override defaults."""
    monkeypatch.setattr(os, "environ", {})
    set_config_environment(monkeypatch, "SERVICE_", maintenance_queue_config_values())
    monkeypatch.setenv("SERVICE_QUEUE_ENABLED", "false")
    monkeypatch.setenv("SERVICE_WORKER_CONCURRENCY", "2")
    monkeypatch.setenv("SERVICE_RAG_MAINTENANCE_EMBEDDING_THREADS", "8")

    config = MaintenanceQueueConfig(_env_file=None)

    assert config.queue_enabled is False
    assert config.worker_concurrency == 2
    assert config.embedding_threads == 8


def test_queue_settings_use_app_settings_env_and_process_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Process environment overrides app_settings.env for maintenance queue knobs."""
    monkeypatch.setattr(os, "environ", {})
    values = config_environment_values("SERVICE_", maintenance_queue_config_values())
    monkeypatch.chdir(tmp_path)
    settings_directory = tmp_path / "module_setting_envs"
    settings_directory.mkdir()
    (settings_directory / "app_settings.env").write_text(
        "".join(f"{name}={value}\n" for name, value in values.items()),
        encoding="utf-8",
    )

    from_dotenv = MaintenanceQueueConfig()
    monkeypatch.setenv("SERVICE_QUEUE_ENABLED", "false")
    from_process_environment = MaintenanceQueueConfig()

    assert from_dotenv.queue_enabled is True
    assert from_process_environment.queue_enabled is False
