"""PostgreSQL maintenance queue and in-memory status cache settings."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared.types.configuration_enums import SettingsModule
from app.shared.utils.config import settings_model_config


class StatusCacheConfig(BaseSettings):
    """Bounded TTL configuration for in-memory readiness and status caches."""

    model_config = settings_model_config(
        env_prefix="SERVICE_",
        module_name=SettingsModule.APP,
    ) | SettingsConfigDict(
        populate_by_name=True,
        frozen=True,
        validate_default=True,
    )

    cache_enabled: Annotated[
        bool,
        Field(description="Enable in-memory TTL response and readiness caching."),
    ] = True
    operational_readiness_ttl_seconds: Annotated[
        int,
        Field(
            description="TTL in seconds for cached operational readiness snapshots.",
            ge=1,
            le=30,
        ),
    ] = 5
    graph_status_ttl_seconds: Annotated[
        int,
        Field(
            description="TTL in seconds for cached graph projection status responses.",
            ge=1,
            le=30,
        ),
    ] = 5
    embedding_health_ttl_seconds: Annotated[
        int,
        Field(
            description="TTL in seconds for cached RAG embedding health responses.",
            ge=1,
            le=60,
        ),
    ] = 10


class MaintenanceQueueConfig(BaseSettings):
    """Validated process settings for the PostgreSQL maintenance job queue."""

    model_config = settings_model_config(
        env_prefix="SERVICE_",
        module_name=SettingsModule.APP,
    ) | SettingsConfigDict(
        populate_by_name=True,
        frozen=True,
        validate_default=True,
    )

    queue_enabled: Annotated[
        bool,
        Field(
            description="Enable submission and background execution of maintenance jobs."
        ),
    ] = True
    embedding_threads: Annotated[
        int,
        Field(
            description="CPU thread budget for background maintenance embedding jobs.",
            ge=1,
            le=32,
            validation_alias="SERVICE_RAG_MAINTENANCE_EMBEDDING_THREADS",
        ),
    ] = 2
    worker_concurrency: Annotated[
        int,
        Field(
            description="Number of concurrent in-process maintenance worker loops.",
            ge=1,
            le=4,
        ),
    ] = 1
    batch_limit: Annotated[
        int,
        Field(
            description="Default maximum chunk batch size per maintenance job.",
            ge=1,
            le=1000,
        ),
    ] = 250
    max_attempts: Annotated[
        int,
        Field(
            description="Maximum execution attempts before transitioning to DEAD_LETTER.",
            ge=1,
            le=10,
        ),
    ] = 3
    lease_seconds: Annotated[
        float,
        Field(
            description="Worker lease duration in seconds before crash-recovery reclaim.",
            gt=0.0,
            le=3600.0,
        ),
    ] = 120.0
    retry_delay_seconds: Annotated[
        float,
        Field(
            description="Backoff delay in seconds before a failed job becomes claimable.",
            ge=0.0,
            le=3600.0,
        ),
    ] = 15.0
    poll_interval_seconds: Annotated[
        float,
        Field(
            description="Fallback worker polling interval in seconds when idle.",
            gt=0.0,
            le=60.0,
        ),
    ] = 20.0
    dedup_cooldown_seconds: Annotated[
        int,
        Field(
            description="Cooldown window in seconds for deduplicating identical requests.",
            ge=0,
            le=3600,
        ),
    ] = 60
    submission_limit: Annotated[
        int,
        Field(
            description="Maximum accepted job submissions per requester window.",
            ge=1,
            le=1000,
        ),
    ] = 6
    submission_window_seconds: Annotated[
        int,
        Field(
            description="Sliding window in seconds for submission rate limiting.",
            ge=1,
            le=3600,
        ),
    ] = 60
