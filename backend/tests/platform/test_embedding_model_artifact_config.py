"""Embedding model artifact settings contracts."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.config_test_data import (
    embedding_artifact_config_values,
    set_config_environment,
)

from app.platform.config.memory_config import (
    EmbeddingModelArtifactConfig,
)


def test_artifact_settings_capture_legacy_environment_aliases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The legacy FastEmbed and Hugging Face environment names remain accepted."""
    hf_home = tmp_path / "hf-home"
    cache_dir = tmp_path / "fastembed-cache"
    set_config_environment(
        monkeypatch,
        "SERVICE_RAG_EMBEDDING_",
        embedding_artifact_config_values(
            hf_home=hf_home,
            fallback_cache_dir=cache_dir,
            endpoint="https://models.example.test/",
            token_path=tmp_path / "token",
        ),
    )
    monkeypatch.setenv("TOKEN_PATH", str(tmp_path / "global-token"))

    config = EmbeddingModelArtifactConfig(_env_file=None)

    assert config.hf_home == hf_home
    assert config.fallback_cache_dir == cache_dir
    assert config.endpoint == "https://models.example.test"
    assert config.token_path == tmp_path / "token"
    assert EmbeddingModelArtifactConfig.model_config["frozen"] is True
    assert EmbeddingModelArtifactConfig.model_config["validate_by_name"] is True
    assert EmbeddingModelArtifactConfig.model_config["validate_by_alias"] is True


def test_artifact_settings_keep_explicit_null_and_literal_cache_paths() -> None:
    """Explicit null and empty legacy paths retain their distinct Path semantics."""
    values = embedding_artifact_config_values(hf_home=None)
    config = EmbeddingModelArtifactConfig(_env_file=None, **values)
    assert config.hf_home is None

    empty = EmbeddingModelArtifactConfig(
        _env_file=None,
        **embedding_artifact_config_values(
            hf_home=Path(""), fallback_cache_dir=Path("")
        ),
    )
    assert empty.hf_home == Path("")
    assert empty.fallback_cache_dir == Path("")

    literal = EmbeddingModelArtifactConfig(
        _env_file=None,
        **embedding_artifact_config_values(
            hf_home=Path("~"),
            fallback_cache_dir=Path("  cache root  "),
        ),
    )
    assert literal.hf_home == Path("~")
    assert literal.fallback_cache_dir == Path("  cache root  ")


def test_artifact_settings_allow_omitted_or_zero_ort_and_require_other_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Omitting or setting ORT_LOAD_CONFIG_FROM_MODEL='0' succeeds while other fields stay required."""
    required_env = {
        "HF_HOME": "null",
        "FASTEMBED_CACHE_DIR": str(tmp_path / "fastembed-cache"),
        "HF_ENDPOINT": "https://huggingface.co",
        "SERVICE_RAG_EMBEDDING_TOKEN_PATH": str(tmp_path / "token"),
    }
    monkeypatch.setattr(os, "environ", dict(required_env))
    omitted = EmbeddingModelArtifactConfig(_env_file=None)
    assert omitted.hf_home is None
    assert omitted.ort_load_config_from_model is None

    monkeypatch.setattr(
        os,
        "environ",
        {**required_env, "ORT_LOAD_CONFIG_FROM_MODEL": "0"},
    )
    explicit_zero = EmbeddingModelArtifactConfig(_env_file=None)
    assert explicit_zero.ort_load_config_from_model == 0
    assert type(explicit_zero.ort_load_config_from_model) is int

    for invalid_value in (False, "0 ", " 0", "null"):
        monkeypatch.delenv("ORT_LOAD_CONFIG_FROM_MODEL", raising=False)
        with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
            EmbeddingModelArtifactConfig(
                _env_file=None,
                **embedding_artifact_config_values(
                    ort_load_config_from_model=invalid_value
                ),
            )

    for missing_key in required_env:
        partial_env = {
            key: value for key, value in required_env.items() if key != missing_key
        }
        monkeypatch.setattr(os, "environ", partial_env)
        with pytest.raises(ValidationError) as failure:
            EmbeddingModelArtifactConfig(_env_file=None)
        errors = failure.value.errors()
        assert len(errors) == 1
        assert errors[0]["type"] == "missing"


@pytest.mark.parametrize(
    ("env_key", "value"),
    (
        ("ORT_LOAD_CONFIG_FROM_MODEL", "null"),
        ("ORT_LOAD_CONFIG_FROM_MODEL", "NULL"),
        ("ORT_LOAD_CONFIG_FROM_MODEL", " null "),
        ("ORT_LOAD_CONFIG_FROM_MODEL", "1"),
        ("ORT_LOAD_CONFIG_FROM_MODEL", "true"),
        ("ORT_LOAD_CONFIG_FROM_MODEL", "false"),
        ("ORT_LOAD_CONFIG_FROM_MODEL", ""),
        ("ORT_LOAD_CONFIG_FROM_MODEL", "0 "),
        ("ORT_LOAD_CONFIG_FROM_MODEL", "\t0"),
        ("SERVICE_RAG_EMBEDDING_ORT_LOAD_CONFIG_FROM_MODEL", "null"),
    ),
)
def test_artifact_settings_reject_unsupported_ort_env_values_even_with_overrides(
    monkeypatch: pytest.MonkeyPatch,
    env_key: str,
    value: str,
) -> None:
    """Invalid ORT env values fail closed and cannot be masked by constructor overrides."""
    set_config_environment(
        monkeypatch,
        "SERVICE_RAG_EMBEDDING_",
        embedding_artifact_config_values(ort_load_config_from_model=None),
    )
    monkeypatch.setenv(env_key, value)
    with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
        EmbeddingModelArtifactConfig(_env_file=None)
    assert os.environ[env_key] == value

    if env_key == "ORT_LOAD_CONFIG_FROM_MODEL":
        for override_value in (None, 0):
            with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
                EmbeddingModelArtifactConfig(
                    _env_file=None,
                    **embedding_artifact_config_values(
                        ort_load_config_from_model=override_value
                    ),
                )


def test_artifact_settings_validate_ort_in_memory_settings_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """memory_settings.env accepts omitted or '0' ORT values and rejects invalid ones."""
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / "module_setting_envs" / "memory_settings.env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(
        EmbeddingModelArtifactConfig.model_config,
        "env_file",
        (Path("module_setting_envs/memory_settings.env"),),
    )
    base_lines = (
        "HF_HOME='null'",
        "FASTEMBED_CACHE_DIR='.fastembed_cache'",
        "HF_ENDPOINT='https://huggingface.co'",
        "SERVICE_RAG_EMBEDDING_TOKEN_PATH='/run/secrets/huggingface-token'",
    )

    env_file.write_text("\n".join(base_lines) + "\n", encoding="utf-8")
    assert EmbeddingModelArtifactConfig().ort_load_config_from_model is None

    env_file.write_text(
        "\n".join((*base_lines, "ORT_LOAD_CONFIG_FROM_MODEL='0'")) + "\n",
        encoding="utf-8",
    )
    assert EmbeddingModelArtifactConfig().ort_load_config_from_model == 0

    for invalid_raw in ("null", "'null'", "1", "true", "''", "'0 '"):
        env_file.write_text(
            "\n".join((*base_lines, f"ORT_LOAD_CONFIG_FROM_MODEL={invalid_raw}"))
            + "\n",
            encoding="utf-8",
        )
        with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
            EmbeddingModelArtifactConfig()


@pytest.mark.parametrize(
    "endpoint",
    (
        "https://user:secret@huggingface.co",
        "https://huggingface.co?token=secret",
        "file:///tmp/models",
    ),
)
def test_artifact_settings_reject_unsafe_or_invalid_endpoints(
    endpoint: str,
) -> None:
    """Endpoint settings cannot embed credentials or switch to a file URL."""
    with pytest.raises(ValidationError) as failure:
        EmbeddingModelArtifactConfig(
            _env_file=None,
            **embedding_artifact_config_values(endpoint=endpoint),
        )
    assert "secret" not in str(failure.value)
