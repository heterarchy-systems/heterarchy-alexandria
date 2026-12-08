"""Persisted embedding maintenance result codecs."""

from __future__ import annotations

from collections.abc import Sequence

from app.operations.application.maintenance_job_queue import (
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    EmbeddingReindexJobResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import MaintenanceJobKind
from app.operations.infrastructure.maintenance_codec.contracts import (
    EmbeddingReindexJobResultPayload,
)
from app.operations.infrastructure.maintenance_codec.scalars import (
    JsonResultValueDecoder,
)
from app.shared.serialization.orjson_codec import dumps_json, loads_json
from app.shared.types.extra_types import JSONObject, JSONValue


class MaintenanceResultCodec:
    """Serialize and decode persisted results by their declared job kind."""

    @staticmethod
    def decode_job_result(
        kind: str | None, payload: bytes | str
    ) -> EmbeddingReindexJobResult:
        """Decode a persisted job result according to the job kind.

        Args:
            kind: Job kind recorded on the status hash.
            payload: Persisted JSON bytes or text from the Redis status hash.

        Returns:
            The kind-specific validated job result.

        Raises:
            MaintenanceQueueUnavailableError: When the kind is unknown.
        """
        if kind == MaintenanceJobKind.EMBEDDING_REINDEX.value:
            return MaintenanceResultCodec.decode_embedding_result(payload)
        raise MaintenanceQueueUnavailableError(
            "Redis maintenance job result kind is unknown"
        )

    @staticmethod
    def encode_embedding_result(result: EmbeddingReindexJobResult) -> bytes:
        """Serialize a bounded result with the shared orjson codec.

        Args:
            result: Immutable embedding reindex result.

        Returns:
            UTF-8 JSON bytes encoded by the shared orjson boundary.
        """
        payload: JSONObject = dict[str, JSONValue](
            **EmbeddingReindexJobResultPayload(
                scanned=result.scanned,
                updated=result.updated,
                skipped=result.skipped,
                warnings=list(result.warnings),
            )
        )
        return dumps_json(payload)

    @staticmethod
    def decode_embedding_result(payload: bytes | str) -> EmbeddingReindexJobResult:
        """Validate and decode a persisted embedding result.

        Args:
            payload: Persisted JSON bytes or text from the Redis status hash.

        Returns:
            Validated immutable embedding reindex result.

        Raises:
            MaintenanceQueueUnavailableError: If the persisted JSON structure or
                warning values are invalid.
        """
        try:
            decoded = loads_json(payload)
        except ValueError as exc:
            raise MaintenanceQueueUnavailableError(
                "Redis maintenance result JSON is invalid"
            ) from exc
        if not isinstance(decoded, dict):
            raise MaintenanceQueueUnavailableError(
                "Redis maintenance result JSON must be an object"
            )
        scanned = JsonResultValueDecoder.integer(decoded.get("scanned"), "scanned")
        updated = JsonResultValueDecoder.integer(decoded.get("updated"), "updated")
        skipped = JsonResultValueDecoder.integer(decoded.get("skipped"), "skipped")
        warnings_raw = decoded.get("warnings", [])
        if not isinstance(warnings_raw, Sequence) or isinstance(
            warnings_raw, str | bytes
        ):
            raise MaintenanceQueueUnavailableError(
                "Redis maintenance result warnings must be a sequence"
            )
        warnings: list[str] = []
        for warning in warnings_raw:
            if not isinstance(warning, str):
                raise MaintenanceQueueUnavailableError(
                    "Redis maintenance result warning must be text"
                )
            warnings.append(warning)
        return EmbeddingReindexJobResult(
            scanned=scanned, updated=updated, skipped=skipped, warnings=tuple(warnings)
        )

    @staticmethod
    def encode_result(
        result: EmbeddingReindexJobResult | None,
    ) -> bytes:
        """Return the canonical persisted result or an empty value for nonterminal work.

        Args:
            result: Optional terminal job result to serialize.

        Returns:
            Encoded UTF-8 JSON bytes, or empty bytes when result is None.
        """
        if isinstance(result, EmbeddingReindexJobResult):
            return MaintenanceResultCodec.encode_embedding_result(result)
        return b""
