"""Application identity and process metadata settings."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared.types.configuration_enums import SettingsModule
from app.shared.utils.config import settings_model_config


class AppConfig(BaseSettings):
    """Explicit application identity and build provenance."""

    model_config = settings_model_config(
        env_prefix="SERVICE_", module_name=SettingsModule.APP
    ) | SettingsConfigDict(populate_by_name=True)

    app_name: Annotated[str, Field(description="Application name.")]
    app_env: Annotated[
        Literal["local", "stage", "prod"], Field(description="Application environment.")
    ]
    app_version: Annotated[str, Field(description="Application version.")]
    app_log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    runtime_revision: Annotated[
        str | None,
        Field(description="Source revision baked into the running application image."),
    ]
    runtime_build_timestamp: Annotated[
        str | None,
        Field(description="Build timestamp baked into the running application image."),
    ]
    secret_encryption_key: Annotated[
        str | None,
        Field(description="Secret encryption key for this app config.", repr=False),
    ]

    @model_validator(mode="after")
    def validate_secret_encryption_key(self) -> AppConfig:
        """Fail closed at config load time when non-local envs omit encryption key."""
        if self.app_env != "local" and (
            self.secret_encryption_key is None or not self.secret_encryption_key.strip()
        ):
            raise ValueError(
                "SERVICE_SECRET_ENCRYPTION_KEY is required outside local env"
            )
        return self
