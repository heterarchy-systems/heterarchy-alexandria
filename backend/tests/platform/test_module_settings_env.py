"""Feature env-file routing, isolation and precedence contracts."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic_settings import BaseSettings
from tests.config_test_data import (
    alexandria_api_settings_values,
    app_config_values,
    config_environment_values,
    database_config_values,
    embedding_artifact_config_values,
    embedding_config_values,
    maintenance_queue_config_values,
    mcp_config_values,
    status_cache_config_values,
    vault_config_values,
)

from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig
from app.platform.config.app_config import AppConfig
from app.platform.config.database_config import DatabaseConfig
from app.platform.config.maintenance_config import (
    MaintenanceQueueConfig,
    StatusCacheConfig,
)
from app.platform.config.mcp_config import McpConfig
from app.platform.config.memory_config import (
    EmbeddingConfig,
    EmbeddingModelArtifactConfig,
)
from app.platform.config.vault_config import VaultConfig

_CASES = (
    (AppConfig, "app", "SERVICE_", app_config_values()),
    (McpConfig, "mcp", "SERVICE_", mcp_config_values()),
    (McpApiConfig, "mcp", "", alexandria_api_settings_values()),
    (EmbeddingConfig, "memory", "SERVICE_", embedding_config_values()),
    (
        EmbeddingModelArtifactConfig,
        "memory",
        "SERVICE_RAG_EMBEDDING_",
        embedding_artifact_config_values(),
    ),
    (VaultConfig, "vault", "SERVICE_", vault_config_values()),
    (DatabaseConfig, "database", "DATABASE_", database_config_values()),
    (StatusCacheConfig, "app", "SERVICE_", status_cache_config_values()),
    (
        MaintenanceQueueConfig,
        "app",
        "SERVICE_",
        maintenance_queue_config_values(),
    ),
)
_GROUPS = ("app", "mcp", "memory", "vault", "database")


def _env_values(prefix: str, values: dict[str, object]) -> dict[str, str]:
    if prefix == "":
        return {
            "ALEXANDRIA_API_URL": str(values["base_url"]),
            "ALEXANDRIA_API_TIMEOUT_SECONDS": str(values["timeout"]),
        }
    return config_environment_values(prefix, values)


def _write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8"
    )


@pytest.mark.parametrize(("model", "group", "prefix", "values"), _CASES)
def test_config_reads_its_own_file_after_working_directory_changes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model: type[BaseSettings],
    group: str,
    prefix: str,
    values: dict[str, object],
) -> None:
    """Imported models resolve cwd files late and reject unrelated feature sources."""
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.chdir(tmp_path)
    filename = f"{group}_settings.env"
    assert all(Path(path).name == filename for path in model.model_config["env_file"])
    expected = model(_env_file=None, **values)
    own_values = _env_values(prefix, values)
    for sibling in _GROUPS:
        if sibling != group:
            _write_env(
                tmp_path / "module_setting_envs" / f"{sibling}_settings.env",
                dict.fromkeys(own_values, "wrong-feature"),
            )
    _write_env(tmp_path / "module_setting_envs" / filename, own_values)

    assert model().model_dump() == expected.model_dump()


def test_process_environment_overrides_feature_file_with_explicit_null(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Process values win over a complete app file and null remains explicit None."""
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.chdir(tmp_path)
    _write_env(
        tmp_path / "module_setting_envs/app_settings.env",
        config_environment_values("SERVICE_", app_config_values(app_name="from-file")),
    )
    monkeypatch.setenv("SERVICE_APP_NAME", "from-process")
    monkeypatch.setenv("SERVICE_SECRET_ENCRYPTION_KEY", "null")

    config = AppConfig()
    assert config.app_name == "from-process"
    assert config.secret_encryption_key is None
