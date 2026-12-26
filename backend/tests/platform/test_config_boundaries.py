"""Independent, required feature configuration boundaries."""

from __future__ import annotations

import os

import pytest
from pydantic import ValidationError
from tests.config_test_data import (
    app_config_values,
    database_config_values,
    embedding_config_values,
    mcp_config_values,
    set_config_environment,
    status_cache_config_values,
    vault_config_values,
)

from app.platform.config.app_config import AppConfig
from app.platform.config.database_config import DatabaseConfig
from app.platform.config.maintenance_config import StatusCacheConfig
from app.platform.config.mcp_config import McpConfig
from app.platform.config.memory_config import EmbeddingConfig
from app.platform.config.vault_config import VaultConfig

_FEATURES = (
    (AppConfig, app_config_values()),
    (McpConfig, mcp_config_values()),
    (EmbeddingConfig, embedding_config_values()),
    (VaultConfig, vault_config_values()),
)


@pytest.mark.parametrize(("model", "values"), _FEATURES)
def test_feature_config_loads_independently_and_rejects_each_missing_field(
    monkeypatch: pytest.MonkeyPatch,
    model: type[AppConfig | McpConfig | EmbeddingConfig | VaultConfig],
    values: dict[str, object],
) -> None:
    """A feature can load without sibling settings but cannot omit its own inputs."""
    monkeypatch.setattr(os, "environ", {})
    config = model(_env_file=None, **values)
    assert set(config.model_dump()) == set(values)
    for name in values:
        remaining = {key: value for key, value in values.items() if key != name}
        with pytest.raises(ValidationError) as failure:
            model(_env_file=None, **remaining)
        errors = failure.value.errors()
        assert len(errors) == 1
        assert errors[0]["type"] == "missing"


def test_embedding_config_reads_explicit_recovery_settings_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recovery controls require explicit values and preserve operator overrides."""
    set_config_environment(monkeypatch, "SERVICE_", embedding_config_values())
    monkeypatch.setenv("SERVICE_RAG_EMBEDDING_RECOVERY_ON_STARTUP", "true")
    monkeypatch.setenv("SERVICE_RAG_EMBEDDING_RECOVERY_ON_VAULT_REINDEX", "false")

    config = EmbeddingConfig(_env_file=None)

    assert config.rag_embedding_recovery_on_startup is True
    assert config.rag_embedding_recovery_on_vault_reindex is False


def test_status_cache_config_provides_defaults_and_validates_ttl_bounds() -> None:
    """In-memory status cache settings default cleanly without external env files and bound TTLs."""
    default_config = StatusCacheConfig(_env_file=None)
    assert default_config.cache_enabled is True
    assert default_config.operational_readiness_ttl_seconds == 5
    assert default_config.graph_status_ttl_seconds == 5
    assert default_config.embedding_health_ttl_seconds == 10

    for ttl_seconds in (0, 31):
        with pytest.raises(ValidationError):
            StatusCacheConfig(
                _env_file=None,
                **status_cache_config_values(
                    operational_readiness_ttl_seconds=ttl_seconds
                ),
            )


@pytest.mark.parametrize(
    "raw_url",
    [
        "postgresql://database-user@postgres/alexandria",
        "postgres://database-user@postgres/alexandria",
        "postgresql+asyncpg://database-user@postgres/alexandria",
    ],
)
def test_database_config_normalizes_postgres_urls_and_rejects_blank(
    monkeypatch: pytest.MonkeyPatch,
    raw_url: str,
) -> None:
    """Database URLs normalize onto asyncpg and reject missing or blank values."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        DatabaseConfig(_env_file=None)
    with pytest.raises(ValidationError, match="database URL must not be blank"):
        DatabaseConfig(_env_file=None, **database_config_values(url="   "))

    config = DatabaseConfig(_env_file=None, **database_config_values(url=raw_url))
    assert config.url == "postgresql+asyncpg://database-user@postgres/alexandria"


def test_mcp_config_redacts_secrets_and_validates_oauth_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP settings redact secrets on failure and enforce complete OAuth metadata."""
    monkeypatch.delenv("SERVICE_MCP_AUTH_MODE", raising=False)
    values = mcp_config_values(mcp_local_approval_key="sensitive-operator-key")
    values.pop("mcp_auth_mode")
    with pytest.raises(ValidationError) as failure:
        McpConfig(_env_file=None, **values)
    assert "sensitive-operator-key" not in str(failure.value)

    with pytest.raises(ValueError, match=r"project.*OAuth"):
        McpConfig(
            _env_file=None,
            **mcp_config_values(
                mcp_oauth_required_scope="alexandria:read-project:restricted"
            ),
        )
    with pytest.raises(ValueError, match="MCP OAuth mode requires"):
        McpConfig(_env_file=None, **mcp_config_values(mcp_auth_mode="oauth2"))

    config = McpConfig(
        _env_file=None,
        **mcp_config_values(
            mcp_auth_mode="oauth2",
            mcp_oauth_issuer="https://auth.example.com",
            mcp_oauth_audience="https://mcp.example.com/mcp",
            mcp_oauth_jwks_url="https://auth.example.com/.well-known/jwks.json",
            mcp_oauth_authorization_servers=(
                "https://auth.example.com, https://backup.example.com"
            ),
            mcp_oauth_required_scope="alexandria:mcp alexandria:read",
        ),
    )
    assert config.mcp_oauth_authorization_server_urls() == (
        "https://auth.example.com",
        "https://backup.example.com",
    )
    restricted = config.model_dump()
    restricted["mcp_oauth_required_scope"] = (
        "alexandria:mcp alexandria:read-project:Project%20A"
    )
    assert McpConfig(_env_file=None, **restricted).mcp_read_project == "Project A"
    restricted["mcp_oauth_required_scope"] += " alexandria:read-project:tenant-b"
    with pytest.raises(ValueError, match="one URL-encoded"):
        McpConfig(_env_file=None, **restricted)
    assert config.mcp_oauth_required_scopes() == (
        "alexandria:mcp",
        "alexandria:read",
    )
