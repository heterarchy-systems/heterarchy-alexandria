"""Docker Compose topology, tuning, and process lifecycle contracts."""

from __future__ import annotations

from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_PATH = REPOSITORY_ROOT / "docker-compose.yml"
ENV_COMPOSE_PATH = REPOSITORY_ROOT / "env-compose.yml"
DOCKERFILE_PATH = REPOSITORY_ROOT / "backend" / "Dockerfile"
ROOT_MAKEFILE_PATH = REPOSITORY_ROOT / "Makefile"
PERFORMANCE_ENV_PATH = REPOSITORY_ROOT / "runtime-performance.env"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_app_processes_extend_one_shared_env_compose_contract() -> None:
    """Backend service should use one explicit application runtime definition."""
    compose = _read(COMPOSE_PATH)
    shared = _read(ENV_COMPOSE_PATH)

    assert compose.count("      file: ./env-compose.yml\n") == 1
    assert compose.count("      service: alexandria-app-base\n") == 1
    assert "x-alexandria-app-base:" not in compose
    assert "x-alexandria-runtime-environment:" not in compose
    assert "      - ./.env\n" not in shared
    assert "      - ./runtime-performance.env\n" in shared
    assert "      - ./module_setting_envs:/module_setting_envs:ro\n" in shared
    # Feature files are mounted, not injected over the image's baked provenance.
    assert "_settings.env" not in shared
    for provenance_key in (
        "SERVICE_RUNTIME_REVISION",
        "SERVICE_RUNTIME_BUILD_TIMESTAMP",
    ):
        assert provenance_key not in shared
    assert "      SERVICE_OBSIDIAN_VAULT_PATH: /vault\n" in shared
    assert "      - ${ALEXANDRIA_HOST_OBSIDIAN_VAULT_PATH}:/vault\n" in shared
    assert "      - embedding-model-cache:/app/cache/embeddings\n" in shared
    assert "  embedding-model-cache:\n" in compose
    assert "fastembed-cache" not in compose
    assert "fastembed-cache" not in shared


def test_runtime_image_build_requires_and_bakes_one_source_revision() -> None:
    """Local images should build Rust once, fail closed without provenance, and bake one revision."""
    dockerfile = _read(DOCKERFILE_PATH)
    makefile = _read(ROOT_MAKEFILE_PATH)

    runtime_stage = dockerfile.index("FROM python:3.14.7-slim-trixie AS runtime")
    native_builder = dockerfile[:runtime_stage]
    runtime = dockerfile[runtime_stage:]

    assert native_builder.count("RUN cargo build") == 1
    assert dockerfile.count("cargo build") == 1
    assert "ALEXANDRIA_BUILD_REVISION" not in native_builder

    seal_arg = runtime.index("ARG ALEXANDRIA_BUILD_REVISION")
    seal_check = runtime.index('RUN case "${ALEXANDRIA_BUILD_REVISION}"', seal_arg)

    assert seal_arg < seal_check
    assert "ALEXANDRIA_BUILD_REVISION must identify the built source tree" in runtime
    assert "SERVICE_RUNTIME_REVISION=${ALEXANDRIA_BUILD_REVISION}" in runtime
    assert "SERVICE_RUNTIME_BUILD_TIMESTAMP=${ALEXANDRIA_BUILD_TIMESTAMP}" in runtime
    assert "SERVICE_RUNTIME_EXPECTED_REVISION" not in dockerfile
    assert "SERVICE_SKILL_BUNDLE_ROOT" not in dockerfile
    assert "runtime_revision:" in makefile
    assert "runtime_rebuild:" in makefile
    assert "docker compose build alexandria-backend" in makefile
    assert "docker compose up -d --no-build --force-recreate" in makefile


def test_compose_execs_uvicorn_with_in_process_maintenance() -> None:
    """The backend owns the HTTP and bounded maintenance lifecycles."""
    compose = _read(COMPOSE_PATH)
    shared = _read(ENV_COMPOSE_PATH)

    assert (
        "/app/.venv/bin/alembic upgrade head && exec /app/.venv/bin/uvicorn app.main:app"
        in compose
    )
    assert "--reload" not in compose
    assert "alexandria-maintenance-worker:" not in compose
    assert "stop_grace_period: 120s" in shared


def test_runtime_tuning_is_explicit_and_separate_from_credentials() -> None:
    """Deterministic embedding performance knobs should not be duplicated in Compose."""
    compose_sources = _read(COMPOSE_PATH) + _read(ENV_COMPOSE_PATH)
    performance = _read(PERFORMANCE_ENV_PATH)
    performance_owned_names = (
        "SERVICE_RAG_EMBEDDING_CACHE_DIR",
        "SERVICE_RAG_EMBEDDING_THREADS",
        "SERVICE_RAG_MAINTENANCE_EMBEDDING_THREADS",
    )

    assert ":-" not in compose_sources
    for name in performance_owned_names:
        assert name not in compose_sources
        assert f"{name}=" in performance


def test_performance_profile_matches_the_measured_single_user_host() -> None:
    """The checked-in profile should preserve a bounded single-user CPU budget."""
    performance = _read(PERFORMANCE_ENV_PATH)

    assert "SERVICE_RAG_EMBEDDING_THREADS=4\n" in performance
    assert "SERVICE_RAG_MAINTENANCE_EMBEDDING_THREADS=8\n" in performance


def test_compose_uses_postgres_as_the_runtime_database() -> None:
    """PostgreSQL should use explicit Alexandria-owned environment mappings."""
    compose = _read(COMPOSE_PATH)
    postgres_start = compose.index("\n  alexandria-postgres:")
    next_sections = [
        idx
        for marker in ("\n  alexandria-", "\nvolumes:")
        if (idx := compose.find(marker, postgres_start + 1)) != -1
    ]
    postgres_end = min(next_sections)
    postgres_service = compose[postgres_start:postgres_end]

    assert "image: pgvector/pgvector:pg17" in postgres_service
    assert "env_file:" not in postgres_service
    assert "DATABASE_URL:" not in compose
    assert 'POSTGRES_DB: "${ALEXANDRIA_POSTGRES_DB}"' in postgres_service
    assert 'POSTGRES_USER: "${ALEXANDRIA_POSTGRES_USER}"' in postgres_service
    assert 'POSTGRES_PASSWORD: "${ALEXANDRIA_POSTGRES_PASSWORD}"' in postgres_service
    assert "pg_isready" in postgres_service
    assert "          - postgres\n" in postgres_service
    assert "- postgres-data:/var/lib/postgresql/data" in postgres_service
    assert "  postgres-data:\n" in compose
