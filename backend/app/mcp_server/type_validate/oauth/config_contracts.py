"""Structural configuration contracts owned by the MCP boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Literal, Protocol

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.mcp_server.type_validate.oauth.mcp_auth_enums import McpAuthMode
from app.shared.types.configuration_enums import SettingsModule
from app.shared.utils.config import settings_model_config


class McpApiConfig(BaseSettings):
    """Environment-backed settings for the MCP HTTP client."""

    model_config = settings_model_config(
        env_prefix="", module_name=SettingsModule.MCP
    ) | SettingsConfigDict(populate_by_name=True)

    base_url: Annotated[
        str,
        Field(
            description="Base URL for the Alexandria API.",
            validation_alias="ALEXANDRIA_API_URL",
        ),
    ]
    timeout: Annotated[
        float,
        Field(
            description="Timeout for the Alexandria API.",
            validation_alias="ALEXANDRIA_API_TIMEOUT_SECONDS",
        ),
    ]

    @classmethod
    def from_env(cls) -> McpApiConfig:
        """Create settings through the typed MCP settings boundary."""
        return cls()

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str) -> str:
        """Normalize the explicitly configured backend URL."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("Alexandria API base URL must not be blank")
        return stripped.rstrip("/")

    @field_validator("timeout")
    @classmethod
    def normalize_timeout(cls, value: float) -> float:
        """Clamp configured timeout to at least one second."""
        return max(1.0, value)


@dataclass(frozen=True, slots=True, kw_only=True)
class NoAuthSettings:
    """Explicit no-authentication MCP transport settings."""

    mode: Literal[McpAuthMode.NONE] = McpAuthMode.NONE


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalOAuth2Settings:
    """Validated non-null settings for external JWT/JWKS OAuth2 protection."""

    mode: Literal[McpAuthMode.OAUTH2] = McpAuthMode.OAUTH2
    issuer: str
    audience: str
    jwks_url: str
    required_scopes: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalOAuth2Settings:
    """Validated non-null settings for self-hosted local MCP OAuth2."""

    mode: Literal[McpAuthMode.LOCAL_OAUTH2] = McpAuthMode.LOCAL_OAUTH2
    issuer: str
    resource: str
    approval_key: str = field(repr=False)
    required_scopes: tuple[str, ...]
    default_scopes: tuple[str, ...]
    access_token_ttl_seconds: int
    refresh_token_ttl_seconds: int
    authorization_code_ttl_seconds: int
    approval_ttl_seconds: int
    pairing_code_ttl_seconds: int
    max_approval_attempts: int


type McpAuthSettings = NoAuthSettings | ExternalOAuth2Settings | LocalOAuth2Settings


# protocol-contract: structural-seam
class McpProtectedResourceConfig(Protocol):
    """Configuration surface required by protected-resource discovery."""

    mcp_oauth_resource: str | None

    def mcp_oauth_required_scopes(self) -> tuple[str, ...]:
        """Return normalized scopes required by the MCP resource."""
        ...

    def mcp_oauth_authorization_server_urls(self) -> tuple[str, ...]:
        """Return authorization-server URLs advertised by the MCP resource."""
        ...
