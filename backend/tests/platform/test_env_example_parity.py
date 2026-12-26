"""Parity checks between module_setting_envs/*.env.example and BaseSettings."""

from __future__ import annotations

import types
from pathlib import Path
from typing import Union, get_args, get_origin

from pydantic_settings import BaseSettings

from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig
from app.platform.config.app_config import AppConfig
from app.platform.config.database_config import DatabaseConfig
from app.platform.config.mcp_config import McpConfig
from app.platform.config.memory_config import (
    EmbeddingConfig,
    EmbeddingModelArtifactConfig,
)
from app.platform.config.vault_config import VaultConfig

_ENV_DIR = Path(__file__).resolve().parents[3] / "module_setting_envs"

_MODULE_MODELS: dict[str, tuple[type[BaseSettings], ...]] = {
    "app_settings.env.example": (AppConfig,),
    "database_settings.env.example": (DatabaseConfig,),
    "mcp_settings.env.example": (McpConfig, McpApiConfig),
    "memory_settings.env.example": (EmbeddingConfig, EmbeddingModelArtifactConfig),
    "vault_settings.env.example": (VaultConfig,),
}


def _parse_env_example(path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        entries[key.strip()] = value.strip().strip("'\"")
    return entries


def _accepts_none(annotation: object) -> bool:
    if annotation is types.NoneType:
        return True
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        return any(_accepts_none(arg) for arg in get_args(annotation))
    return False


def test_env_examples_match_settings_models_and_nullability() -> None:
    """Each .env.example must declare every model env key and use null only when nullable."""
    for filename, models in _MODULE_MODELS.items():
        env_values = _parse_env_example(_ENV_DIR / filename)
        expected_fields: dict[str, tuple[bool, bool]] = {}
        for model in models:
            prefix = str(model.model_config.get("env_prefix", ""))
            for field_name, field_info in model.model_fields.items():
                alias = field_info.validation_alias
                env_key = (
                    alias if isinstance(alias, str) else f"{prefix}{field_name}".upper()
                )
                expected_fields[env_key] = (
                    field_info.is_required(),
                    _accepts_none(field_info.annotation),
                )

        assert set(env_values) == set(expected_fields), filename
        for env_key, (is_required, allows_none) in expected_fields.items():
            value = env_values[env_key]
            if value == "null":
                assert allows_none, (
                    f"{filename}: {env_key} uses null but is non-nullable"
                )
            if is_required:
                assert value != "", f"{filename}: required {env_key} is empty"
