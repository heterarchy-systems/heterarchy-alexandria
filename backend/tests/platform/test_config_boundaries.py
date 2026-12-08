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
    redis_config_values,
    service_config_values,
    set_config_environment,
    vault_config_values,
)

from app.platform.config.app_config import AppConfig
from app.platform.config.database_config import DatabaseConfig
from app.platform.config.mcp_config import McpConfig
from app.platform.config.memory_config import EmbeddingConfig
from app.platform.config.redis_config import RedisConfig
from app.platform.config.vault_config import VaultConfig

_FEATURES = (
    (AppConfig, app_config_values()),
    (McpConfig, mcp_config_values()),
    (EmbeddingConfig, embedding_config_values()),
    (VaultConfig, vault_config_values()),
)


def test_feature_configs_partition_existing_environment_contract() -> None:
    """Each former service field has exactly one owner and requires explicit input."""
    owners: set[str] = set()
    for model, values in _FEATURES:
        fields = model.model_fields
        assert set(fields) == set(values)
        assert not owners.intersection(fields)
        assert all(
            field.is_required() and field.default_factory is None
            for field in fields.values()
        )
        owners.update(fields)
    assert owners == set(service_config_values())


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


def test_redis_config_validates_url_normalization_and_ttl_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redis settings require explicit fields, normalize blank URLs, and bound TTL."""
    monkeypatch.delenv("SERVICE_REDIS_MAX_CONNECTIONS", raising=False)
    with pytest.raises(ValidationError):
        RedisConfig(_env_file=None)

    assert RedisConfig(_env_file=None, **redis_config_values(url=None)).url is None
    assert RedisConfig(_env_file=None, **redis_config_values(url="   ")).url is None
    for ttl_seconds in (0, 31):
        with pytest.raises(ValidationError):
            RedisConfig(
                _env_file=None,
                **redis_config_values(operational_readiness_ttl_seconds=ttl_seconds),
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
    assert config.mcp_oauth_required_scopes() == (
        "alexandria:mcp",
        "alexandria:read",
    )
