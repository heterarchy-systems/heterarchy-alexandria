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
