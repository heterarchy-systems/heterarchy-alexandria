"""Embedding model artifact settings contracts."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.platform.config.memory_config import (
    EmbeddingModelArtifactConfig,
)
from tests.config_test_data import (
    embedding_artifact_config_values,
    set_config_environment,
)


def test_artifact_settings_require_every_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """Artifact acquisition requires all paths and endpoint settings explicitly."""
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    with pytest.raises(ValidationError):
        EmbeddingModelArtifactConfig(_env_file=None)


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


def test_token_path_uses_only_the_explicit_service_setting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The generic Hugging Face token path cannot override service configuration."""
    set_config_environment(
        monkeypatch,
        "SERVICE_RAG_EMBEDDING_",
        embedding_artifact_config_values(token_path=tmp_path / "service-token"),
    )
    monkeypatch.setenv("TOKEN_PATH", str(tmp_path / "global-token"))

    config = EmbeddingModelArtifactConfig(_env_file=None)

    assert config.token_path == tmp_path / "service-token"


def test_artifact_settings_keep_explicit_null_and_literal_cache_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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


def test_artifact_settings_accept_python_field_names() -> None:
    """Composition code can provide the typed config fields directly."""
    config = EmbeddingModelArtifactConfig(
        _env_file=None,
        **embedding_artifact_config_values(
            fallback_cache_dir=Path("  literal cache  "),
            token_path=Path("token"),
        ),
    )

    assert config.hf_home is None
    assert config.fallback_cache_dir == Path("  literal cache  ")
    assert config.endpoint == "https://huggingface.co"
    assert config.token_path == Path("token")


def test_artifact_settings_reject_process_wide_ort_model_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ORT model-side configuration remains disabled before provider bootstrap."""
    monkeypatch.delenv("ORT_LOAD_CONFIG_FROM_MODEL", raising=False)
    omitted_values = {
        key: value
        for key, value in embedding_artifact_config_values().items()
        if key != "ort_load_config_from_model"
    }
    config_omitted = EmbeddingModelArtifactConfig(_env_file=None, **omitted_values)
    assert config_omitted.ort_load_config_from_model is None

    config_none = EmbeddingModelArtifactConfig(
        _env_file=None,
        **embedding_artifact_config_values(ort_load_config_from_model=None),
    )
    assert config_none.ort_load_config_from_model is None

    config_with_override = EmbeddingModelArtifactConfig(
        _env_file=None,
        **embedding_artifact_config_values(ort_load_config_from_model=0),
    )
    assert config_with_override.ort_load_config_from_model == 0

    for invalid_value in (False, "0 ", " 0", "null"):
        with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
            EmbeddingModelArtifactConfig(
                _env_file=None,
                **embedding_artifact_config_values(
                    ort_load_config_from_model=invalid_value
                ),
            )


def test_artifact_settings_allow_omitted_ort_env_var_and_require_other_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Omitting ORT_LOAD_CONFIG_FROM_MODEL yields None while other fields stay required."""
    required_env = {
        "HF_HOME": "null",
        "FASTEMBED_CACHE_DIR": str(tmp_path / "fastembed-cache"),
        "HF_ENDPOINT": "https://huggingface.co",
        "SERVICE_RAG_EMBEDDING_TOKEN_PATH": str(tmp_path / "token"),
    }
    monkeypatch.setattr(os, "environ", dict(required_env))

    config = EmbeddingModelArtifactConfig(_env_file=None)

    assert config.hf_home is None
    assert config.fallback_cache_dir == tmp_path / "fastembed-cache"
    assert config.endpoint == "https://huggingface.co"
    assert config.token_path == tmp_path / "token"
    assert config.ort_load_config_from_model is None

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


def test_artifact_settings_accept_explicit_zero_ort_env_var(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Exact '0' in ORT_LOAD_CONFIG_FROM_MODEL parses to integer zero."""
    monkeypatch.setattr(
        os,
        "environ",
        {
            "HF_HOME": "null",
            "FASTEMBED_CACHE_DIR": str(tmp_path / "fastembed-cache"),
            "HF_ENDPOINT": "https://huggingface.co",
            "SERVICE_RAG_EMBEDDING_TOKEN_PATH": str(tmp_path / "token"),
            "ORT_LOAD_CONFIG_FROM_MODEL": "0",
        },
    )

    config = EmbeddingModelArtifactConfig(_env_file=None)

    assert config.hf_home is None
    assert config.ort_load_config_from_model == 0
    assert type(config.ort_load_config_from_model) is int


@pytest.mark.parametrize(
    "value",
    (
        "null",
        "NULL",
        "Null",
        " null ",
        "1",
        "true",
        "false",
        "2",
        "",
        "0 ",
        " 0",
        "\t0",
    ),
)
def test_artifact_settings_reject_unsupported_ort_model_configuration(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    """The typed process setting rejects enabled and unsupported values unchanged."""
    set_config_environment(
        monkeypatch,
        "SERVICE_RAG_EMBEDDING_",
        embedding_artifact_config_values(ort_load_config_from_model=None),
    )
    monkeypatch.setenv("ORT_LOAD_CONFIG_FROM_MODEL", value)

    with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
        EmbeddingModelArtifactConfig(_env_file=None)

    assert os.environ["ORT_LOAD_CONFIG_FROM_MODEL"] == value


def test_artifact_settings_reject_prefixed_null_ort_env_var(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The prefixed ORT switch alias cannot bypass validation via 'null'."""
    set_config_environment(
        monkeypatch,
        "SERVICE_RAG_EMBEDDING_",
        embedding_artifact_config_values(ort_load_config_from_model=None),
    )
    monkeypatch.setenv("SERVICE_RAG_EMBEDDING_ORT_LOAD_CONFIG_FROM_MODEL", "null")

    with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
        EmbeddingModelArtifactConfig(_env_file=None)


@pytest.mark.parametrize("process_value", ("null", "NULL", "1", "", "0 ", " 0"))
@pytest.mark.parametrize("override_value", (None, 0))
def test_artifact_settings_fail_closed_when_process_ort_env_is_invalid(
    monkeypatch: pytest.MonkeyPatch,
    process_value: str,
    override_value: int | None,
) -> None:
    """Constructor overrides cannot mask an invalid process-wide ORT env value."""
    monkeypatch.setenv("ORT_LOAD_CONFIG_FROM_MODEL", process_value)

    with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
        EmbeddingModelArtifactConfig(
            _env_file=None,
            **embedding_artifact_config_values(
                ort_load_config_from_model=override_value
            ),
        )


@pytest.mark.parametrize(
    "raw_assignment",
    (
        "null",
        "'null'",
        '"null"',
        "NULL",
        "' null '",
        "",
        "1",
        "true",
        "false",
        "2",
        "'0 '",
        "' 0'",
    ),
)
def test_artifact_settings_reject_invalid_ort_value_in_memory_settings_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw_assignment: str,
) -> None:
    """Invalid ORT_LOAD_CONFIG_FROM_MODEL values in memory_settings.env fail closed."""
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.chdir(tmp_path)
    env_file = tmp_path / "module_setting_envs" / "memory_settings.env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(
        "\n".join(
            (
                "HF_HOME='null'",
                "FASTEMBED_CACHE_DIR='.fastembed_cache'",
                "HF_ENDPOINT='https://huggingface.co'",
                "SERVICE_RAG_EMBEDDING_TOKEN_PATH='/run/secrets/huggingface-token'",
                f"ORT_LOAD_CONFIG_FROM_MODEL={raw_assignment}",
            )
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="ORT_LOAD_CONFIG_FROM_MODEL"):
        EmbeddingModelArtifactConfig()


def test_artifact_settings_allow_omitted_or_zero_ort_in_memory_settings_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """memory_settings.env may omit ORT_LOAD_CONFIG_FROM_MODEL or set it to '0'."""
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
    omitted_config = EmbeddingModelArtifactConfig()
    assert omitted_config.hf_home is None
    assert omitted_config.ort_load_config_from_model is None

    env_file.write_text(
        "\n".join((*base_lines, "ORT_LOAD_CONFIG_FROM_MODEL='0'")) + "\n",
        encoding="utf-8",
    )
    zero_config = EmbeddingModelArtifactConfig()
    assert zero_config.hf_home is None
    assert zero_config.ort_load_config_from_model == 0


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
