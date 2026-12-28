"""Numerical parity between frozen pre-cutover FastEmbed evidence and Rust."""

from __future__ import annotations

import importlib.util
import json
import math
import os
import shutil
import sysconfig
import tempfile
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Protocol, cast

from fastembed_runtime import (
    DEFAULT_FASTEMBED_CACHE,
    FastEmbedRuntimeBootstrap,
    FastEmbedRuntimeModule,
    FastEmbedRuntimeSession,
    bootstrap_cached_fastembed_runtime,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DIR = DEFAULT_FASTEMBED_CACHE
CORPUS_PATH = (
    REPOSITORY_ROOT
    / "native/corpora/bulk_embedding/v1/python_fastembed_numerical_baseline.json"
)
MODULE_NAME = "heterarchy_alexandria_native"
THREADS = 4
BATCH_SIZE = 16
RUST_FASTEMBED_VERSION = "5.17.4"
EXPECTED_MODEL = "intfloat/multilingual-e5-small"
EXPECTED_PROVIDER = "FASTEMBED_LOCAL"
EXPECTED_DIMENSIONS = 384
MAX_ABSOLUTE_DIFFERENCE = 1e-4
MIN_COSINE_SIMILARITY = 0.99999


type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


class NativeModule(FastEmbedRuntimeModule, Protocol):
    """Narrow native extension surface used by this numerical gate."""

    def compute_contract_version(self) -> int: ...


def main() -> int:
    cache_dir = Path(
        os.environ.get("ALEXANDRIA_FASTEMBED_PARITY_CACHE", str(DEFAULT_CACHE_DIR))
    ).resolve()
    corpus = _load_json_object(CORPUS_PATH)
    provider = _require_object(corpus, "provider")
    _validate_frozen_provider(provider)
    documents = [
        _require_object_value(value) for value in _require_list(corpus, "documents")
    ]
    queries = [
        _require_object_value(value) for value in _require_list(corpus, "queries")
    ]
    frozen_document_vectors = [
        _require_float_list(case.get("vector")) for case in documents
    ]
    frozen_query_vectors = [_require_float_list(case.get("vector")) for case in queries]

    with tempfile.TemporaryDirectory(
        prefix="heterarchy-fastembed-parity-"
    ) as directory:
        native_module = _load_native_module(Path(directory))
        runtime = bootstrap_cached_fastembed_runtime(
            native_module,
            cache_dir,
            threads=THREADS,
        )
        native_document_vectors = _native_document_vectors(
            native_module,
            documents,
            provider=provider,
            runtime=runtime,
        )
        native_query_vectors = _native_query_vectors(
            runtime.session,
            queries,
        )

    document_metrics = _compare_vectors(
        frozen_document_vectors,
        native_document_vectors,
    )
    query_metrics = _compare_vectors(frozen_query_vectors, native_query_vectors)
    print(
        "fastembed-frozen-numerical-parity: PASS "
        f"document_cases={len(documents)} query_cases={len(queries)} "
        f"dimensions={EXPECTED_DIMENSIONS} "
        f"document_max_abs_diff={document_metrics['max_abs_diff']:.8g} "
        f"document_min_cosine={document_metrics['min_cosine']:.10f} "
        f"query_max_abs_diff={query_metrics['max_abs_diff']:.8g} "
        f"query_min_cosine={query_metrics['min_cosine']:.10f}"
    )
    return 0


def _validate_frozen_provider(provider: dict[str, JsonValue]) -> None:
    if _require_string(provider, "provider_name") != EXPECTED_PROVIDER:
        raise AssertionError("frozen embedding provider identity drift")
    if _require_string(provider, "model_name") != EXPECTED_MODEL:
        raise AssertionError("frozen embedding model identity drift")
    if _require_int(provider, "dimensions") != EXPECTED_DIMENSIONS:
        raise AssertionError("frozen embedding dimension drift")
    if _require_string(provider, "pooling_mode") != "mean":
        raise AssertionError("frozen embedding pooling drift")
    if provider.get("normalize") is not True:
        raise AssertionError("frozen embedding normalization drift")
    if not _require_string(provider, "document_input_format").endswith(
        "+e5-passage-prefix-v1"
    ):
        raise AssertionError("frozen embedding document input format drift")


def _native_document_vectors(
    native_module: NativeModule,
    documents: list[dict[str, JsonValue]],
    *,
    provider: dict[str, JsonValue],
    runtime: FastEmbedRuntimeBootstrap,
) -> list[list[float]]:
    if native_module.compute_contract_version() != 5:
        raise AssertionError("native compute contract version must be 5")
    from app.memory.application.retrieval.embeddings.embedding_contract import EmbeddingDocument
    from app.memory.application.retrieval.embeddings.embedding_fingerprint import EmbeddingFingerprint

    model = EmbeddingFingerprint(
        provider=EXPECTED_PROVIDER,
        model=EXPECTED_MODEL,
        provider_version=RUST_FASTEMBED_VERSION,
        pooling_mode="mean",
        normalize=True,
        dimensions=EXPECTED_DIMENSIONS,
        document_input_format=_require_string(provider, "document_input_format"),
    )
    inputs = [
        EmbeddingDocument(
            item_id=_require_string(case, "case_id"),
            content=_require_string(case, "content"),
            title=_optional_string(case, "title"),
            heading=_optional_string(case, "heading"),
        )
        for case in documents
    ]
    # Count rejection must precede item validation and model inference.
    oversized = [replace(inputs[0], item_id="")] * 100_001
    try:
        runtime.session.embed_documents(model, oversized, BATCH_SIZE)
    except ValueError as error:
        if "item limit" not in str(error):
            raise
    else:
        raise AssertionError("oversized embedding input reached inference")
    records = runtime.session.embed_documents(model, inputs, BATCH_SIZE)
    if [row[0] for row in records] != [doc.item_id for doc in inputs]:
        raise AssertionError("native embedding record identity or order drift")
    return [_require_float_list(vector) for _, vector in records]


def _native_query_vectors(
    session: FastEmbedRuntimeSession,
    queries: list[dict[str, JsonValue]],
) -> list[list[float]]:
    return [
        [
            float(value)
            for value in session.embed_query(
                f"query: {_require_string(case, 'query').strip()}",
            )
        ]
        for case in queries
    ]


def _compare_vectors(
    frozen_vectors: list[list[float]],
    native_vectors: list[list[float]],
) -> dict[str, float]:
    if len(frozen_vectors) != len(native_vectors):
        raise AssertionError("embedding implementation cardinality mismatch")
    max_abs_diff = 0.0
    min_cosine = 1.0
    for index, (frozen_vector, native_vector) in enumerate(
        zip(frozen_vectors, native_vectors, strict=True)
    ):
        if len(frozen_vector) != len(native_vector):
            raise AssertionError(f"case {index}: embedding dimension mismatch")
        if len(native_vector) != EXPECTED_DIMENSIONS:
            raise AssertionError(
                f"case {index}: expected {EXPECTED_DIMENSIONS} dimensions"
            )
        abs_diff = max(
            abs(frozen_value - native_value)
            for frozen_value, native_value in zip(
                frozen_vector,
                native_vector,
                strict=True,
            )
        )
        cosine = _cosine_similarity(frozen_vector, native_vector)
        max_abs_diff = max(max_abs_diff, abs_diff)
        min_cosine = min(min_cosine, cosine)
        if abs_diff > MAX_ABSOLUTE_DIFFERENCE:
            raise AssertionError(
                f"case {index}: max absolute difference {abs_diff} exceeds "
                f"{MAX_ABSOLUTE_DIFFERENCE}"
            )
        if cosine < MIN_COSINE_SIMILARITY:
            raise AssertionError(
                f"case {index}: cosine similarity {cosine} below "
                f"{MIN_COSINE_SIMILARITY}"
            )
        native_norm = math.sqrt(sum(value * value for value in native_vector))
        if abs(native_norm - 1.0) > 1e-4:
            raise AssertionError(f"case {index}: native vector is not normalized")
    return {"max_abs_diff": max_abs_diff, "min_cosine": min_cosine}


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def _load_native_module(temp_root: Path) -> NativeModule:
    library = _native_library_path()
    suffix_value = sysconfig.get_config_var("EXT_SUFFIX")
    if not isinstance(suffix_value, str) or not suffix_value:
        raise RuntimeError("Python EXT_SUFFIX is unavailable")
    destination = temp_root / f"{MODULE_NAME}{suffix_value}"
    shutil.copy2(library, destination)
    specification = importlib.util.spec_from_file_location(MODULE_NAME, destination)
    if specification is None or specification.loader is None:
        raise RuntimeError(f"unable to load native extension from {destination}")
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    if not isinstance(module, ModuleType):
        raise RuntimeError("native extension loader returned an invalid module")
    loaded_path = Path(str(module.__file__)).resolve()
    if loaded_path != destination.resolve():
        raise RuntimeError(f"native provenance mismatch: loaded {loaded_path}")
    return cast(NativeModule, module)


def _native_library_path() -> Path:
    configured = os.environ.get("HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY")
    if configured:
        path = Path(configured).resolve()
        if path.is_file():
            return path
        raise FileNotFoundError(f"configured native library does not exist: {path}")
    target = REPOSITORY_ROOT / "native/target/debug"
    for name in (
        "libheterarchy_alexandria_native.dylib",
        "libheterarchy_alexandria_native.so",
        "heterarchy_alexandria_native.dll",
    ):
        candidate = target / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"native extension artifact is missing under {target}")


def _load_json_object(path: Path) -> dict[str, JsonValue]:
    value = cast(JsonValue, json.loads(path.read_text(encoding="utf-8")))
    return _require_object_value(value)


def _require_object(
    value: dict[str, JsonValue],
    key: str,
) -> dict[str, JsonValue]:
    return _require_object_value(value.get(key))


def _require_object_value(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise TypeError("expected JSON object")
    return value


def _require_list(value: dict[str, JsonValue], key: str) -> list[JsonValue]:
    candidate = value.get(key)
    if not isinstance(candidate, list):
        raise TypeError(f"expected JSON list at {key}")
    return candidate


def _require_string(value: dict[str, JsonValue], key: str) -> str:
    candidate = value.get(key)
    if not isinstance(candidate, str):
        raise TypeError(f"expected JSON string at {key}")
    return candidate


def _optional_string(value: dict[str, JsonValue], key: str) -> str | None:
    candidate = value.get(key)
    if candidate is None or isinstance(candidate, str):
        return candidate
    raise TypeError(f"expected optional JSON string at {key}")


def _require_int(value: dict[str, JsonValue], key: str) -> int:
    candidate = value.get(key)
    if not isinstance(candidate, int) or isinstance(candidate, bool):
        raise TypeError(f"expected JSON integer at {key}")
    return candidate


def _require_float_list(value: JsonValue) -> list[float]:
    if not isinstance(value, list):
        raise TypeError("expected vector list")
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int | float):
            raise TypeError("expected numeric vector value")
        result.append(float(item))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
