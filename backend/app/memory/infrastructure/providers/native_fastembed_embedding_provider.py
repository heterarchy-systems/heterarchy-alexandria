"""Fail-closed Rust FastEmbed adapter for the existing embedding provider contract."""

from __future__ import annotations

from array import array
from collections.abc import Sequence
from functools import lru_cache
from threading import Lock
from time import monotonic
from typing import Protocol, cast

from app.memory.application.retrieval.embeddings.embedding_contract import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_THREADS,
    EMBEDDING_DOCUMENT_INPUT_FORMAT,
    EmbeddingDocument,
    EmbeddingProvider,
)
from app.memory.application.retrieval.embeddings.embedding_fingerprint import (
    EmbeddingFingerprint,
)
from app.memory.infrastructure.providers.embedding_model_artifacts import (
    EmbeddingModelArtifactSink,
    stream_embedding_model_artifacts,
)
from app.platform.config.memory_config import (
    EmbeddingModelArtifactConfig,
)
from app.shared.infrastructure.native_compute.native_compute_extension import (
    NativeComputeContractModule,
    load_native_compute_module,
)

_NATIVE_EMBEDDING_RUNTIME_VERSION = 5
_NATIVE_FASTEMBED_VERSION = "5.17.4"
_NATIVE_PROVIDER_NAME = "FASTEMBED_LOCAL"
_NATIVE_POOLING_MODE = "mean"
_NATIVE_BATCH_SIZE = 16
_MAX_F32 = float.fromhex("0x1.fffffep+127")
_E5_QUERY_PREFIX = "query: "
_E5_DOCUMENT_INPUT_FORMAT = f"{EMBEDDING_DOCUMENT_INPUT_FORMAT}+e5-passage-prefix-v1"


# protocol-contract: structural-seam
class NativeFastEmbedSession(Protocol):
    """Opaque provider-owned Rust session exposing only inference operations."""

    def embed_documents(
        self,
        model: EmbeddingFingerprint,
        documents: Sequence[EmbeddingDocument],
        batch_size: int,
    ) -> list[tuple[str, list[float]]]:
        """Prepare passages in Rust and return ordered pairs of chunk IDs and vectors."""

    def embed_query(self, query_input: str) -> list[float]:
        """Embed one exact E5-prefixed query through this session."""


# protocol-contract: structural-seam
class NativeEmbeddingRuntimeBuilder(EmbeddingModelArtifactSink, Protocol):
    """Own transferred native buffers until validated initialization or cleanup."""

    def finish(self) -> NativeFastEmbedSession:
        """Consume the buffers and return the initialized opaque session."""

    def close(self) -> None:
        """Discard pending buffers; repeated cleanup after finish is harmless."""


# protocol-contract: structural-seam
class NativeFastEmbedModule(NativeComputeContractModule, Protocol):
    """Native extension surface required by the Rust embedding provider."""

    def embedding_runtime_contract_version(self) -> int:
        """Return the explicit artifact-bootstrap runtime contract version."""

    def create_multilingual_e5_runtime_builder(
        self,
        threads: int,
    ) -> NativeEmbeddingRuntimeBuilder:
        """Create an ephemeral owner for model buffers transferred in chunks."""


class NativeFastEmbedEmbeddingProvider(EmbeddingProvider):
    """Own model acquisition while delegating all inference to Rust FastEmbed.

    One provider owns one opaque native session for its lifetime. Python transfers
    bounded chunks; Rust owns inference state and its normal session lifetime. The
    persisted fingerprint does not identify model bytes and cannot establish
    compatibility after loss of the original cache.
    """

    def __init__(
        self,
        native_module: NativeFastEmbedModule,
        cache_dir: str | None,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
        threads: int = DEFAULT_EMBEDDING_THREADS,
        *,
        artifact_config: EmbeddingModelArtifactConfig,
    ) -> None:
        """Initialize one validated native provider configuration.

        Args:
            artifact_config: Captured settings for Python-owned artifact effects.
        """
        if model_name != DEFAULT_EMBEDDING_MODEL:
            raise ValueError(
                "NATIVE_EMBEDDING_CONFIG_ERROR: only multilingual-e5-small is supported"
            )
        if dimensions != DEFAULT_EMBEDDING_DIMENSIONS:
            raise ValueError(
                "NATIVE_EMBEDDING_CONFIG_ERROR: native multilingual-e5-small requires "
                f"{DEFAULT_EMBEDDING_DIMENSIONS} dimensions"
            )
        if threads < 1:
            raise ValueError("NATIVE_EMBEDDING_CONFIG_ERROR: threads must be positive")
        if (
            native_module.embedding_runtime_contract_version()
            != _NATIVE_EMBEDDING_RUNTIME_VERSION
        ):
            raise ValueError(
                "NATIVE_EMBEDDING_CONFIG_ERROR: expected runtime contract version 5"
            )
        self._native_module = native_module
        self._model_name = model_name
        self._dimensions = dimensions
        self._cache_dir = cache_dir
        self._threads = threads
        # Query inference is 18-36 ms of a 40-90 ms recall and agents repeat
        # queries (brief then recall, retries), so recent vectors are replayed.
        self._cached_query_vector = lru_cache(maxsize=512)(self._query_vector)
        self._artifact_config = artifact_config
        self._bootstrap_lock = Lock()
        self._session: NativeFastEmbedSession | None = None
        self._active_batches = 0
        self._last_batch_end: float | None = None

    @property
    def provider_name(self) -> str:
        """Return the persisted provider identity shared with the current provider."""
        return _NATIVE_PROVIDER_NAME

    @property
    def model_name(self) -> str:
        """Return the multilingual E5 model identifier."""
        return self._model_name

    @property
    def dimensions(self) -> int:
        """Return the validated embedding dimensions."""
        return self._dimensions

    @property
    def provider_version(self) -> str:
        """Return the Rust FastEmbed implementation version."""
        return _NATIVE_FASTEMBED_VERSION

    @property
    def pooling_mode(self) -> str:
        """Return the frozen multilingual E5 pooling contract."""
        return _NATIVE_POOLING_MODE

    @property
    def document_input_format(self) -> str:
        """Return the metadata composition plus E5 passage-prefix contract."""
        return _E5_DOCUMENT_INPUT_FORMAT

    def embed_documents(
        self, documents: Sequence[EmbeddingDocument]
    ) -> list[list[float]]:
        """Validate one ordered native batch before any vector can reach storage."""
        if not documents:
            return []
        with self._bootstrap_lock:
            self._active_batches += 1
        try:
            records = self._runtime_session().embed_documents(
                self.fingerprint(), documents, _NATIVE_BATCH_SIZE
            )
            if len(records) != len(documents):
                raise ValueError(
                    "NATIVE_EMBEDDING_OUTPUT_ERROR: unexpected record cardinality"
                )
            vectors: list[list[float]] = []
            for document, (item_id, vector) in zip(documents, records, strict=True):
                if item_id != document.item_id:
                    raise ValueError(
                        "NATIVE_EMBEDDING_OUTPUT_ERROR: record identity drift"
                    )
                vectors.append(_validated_vector(vector, self.dimensions, "document"))
            return vectors
        finally:
            with self._bootstrap_lock:
                self._active_batches -= 1
                self._last_batch_end = monotonic()

    def release_idle_session(self, cutoff: float) -> None:
        """Ignore a stale worker idle check if another batch started or finished."""
        with self._bootstrap_lock:
            if (
                self._active_batches == 0
                and self._last_batch_end is not None
                and self._last_batch_end <= cutoff
            ):
                self._session = None
                self._last_batch_end = None

    def embed_query(self, text: str) -> list[float]:
        """Embed one query with the exact current Python E5 prefix semantics.

        Args:
            text: Search query text before E5 prefix composition.
        """
        return list(self._cached_query_vector(text.strip()))

    def _query_vector(self, text: str) -> array[float]:
        """Run native inference for one stripped query and validate the vector.

        Native query values are f32, so caching them at that width is lossless.
        """
        vector = self._runtime_session().embed_query(f"{_E5_QUERY_PREFIX}{text}")
        return array("f", _validated_vector(vector, self.dimensions, "query"))

    def _runtime_session(self) -> NativeFastEmbedSession:
        """Publish a session only after acquisition and native initialization finish."""
        session = self._session
        if session is not None:
            return session
        with self._bootstrap_lock:
            session = self._session
            if session is None:
                builder = self._native_module.create_multilingual_e5_runtime_builder(
                    self._threads
                )
                try:
                    stream_embedding_model_artifacts(
                        self._cache_dir, self._artifact_config, builder
                    )
                    session = builder.finish()
                finally:
                    builder.close()
                self._session = session
            return session


def create_native_fastembed_embedding_provider(
    cache_dir: str | None,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
    threads: int = DEFAULT_EMBEDDING_THREADS,
    *,
    artifact_config: EmbeddingModelArtifactConfig,
) -> NativeFastEmbedEmbeddingProvider:
    """Create the fail-closed native embedding provider over the shared extension.

    Args:
        artifact_config: Captured settings for Python-owned artifact effects.
    """
    module = cast(NativeFastEmbedModule, load_native_compute_module())
    return NativeFastEmbedEmbeddingProvider(
        native_module=module,
        model_name=model_name,
        dimensions=dimensions,
        cache_dir=cache_dir,
        threads=threads,
        artifact_config=artifact_config,
    )


def _validated_vector(
    # Broad type justified: native extension output is untrusted runtime data validated element-wise.
    values: Sequence[object],
    expected_dimensions: int,
    label: str,
) -> list[float]:
    if len(values) != expected_dimensions:
        raise ValueError(
            f"NATIVE_EMBEDDING_OUTPUT_ERROR: {label} vector has unexpected dimensions"
        )
    vector: list[float] = []
    for value in values:
        if type(value) is float:
            number = value
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
        else:
            raise ValueError(
                f"NATIVE_EMBEDDING_OUTPUT_ERROR: {label} vector contains a non-number"
            )
        if not -_MAX_F32 <= number <= _MAX_F32:
            raise ValueError(
                f"NATIVE_EMBEDDING_OUTPUT_ERROR: {label} vector contains a non-finite float32 value"
            )
        vector.append(number)
    return vector
