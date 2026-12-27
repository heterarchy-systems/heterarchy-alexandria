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
        ("ORT_LOAD_CONFIG_FROM_MODEL", "1"),
        ("ORT_LOAD_CONFIG_FROM_MODEL", "0 "),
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
