"""Native Rust adapter for deterministic Obsidian graph projection compute."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypedDict, cast

from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
    ObsidianGraphProjectionEdge,
    ObsidianGraphProjectionIssue,
    ObsidianGraphProjectionNode,
    ObsidianGraphProjectionSourceMetrics,
    ObsidianGraphProjectionSourceSnapshot,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianRelationType,
)
from app.obsidian.domain.event_enum.obsidian_graph_enums import (
    ObsidianGraphProjectionIssueCode,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    ObsidianGraphProjectionSourceEdge,
    ObsidianGraphProjectionSourceNote,
)
from app.shared.infrastructure.native_compute.native_compute_extension import (
    NativeComputeContractModule,
    load_native_compute_module,
)
from app.shared.infrastructure.native_compute.native_wire_values import (
    wire_array,
    wire_integer,
    wire_object,
    wire_required_text,
)
from app.shared.serialization.orjson_codec import dumps_json, loads_json
from app.shared.types.extra_types import JSONValue

_NATIVE_GRAPH_COMPUTE_VERSION = 1


class _GraphComputeWire(TypedDict):
    contract_version: int
    graph_compute_version: int
    batch_size: int
    include_batches: bool
    include_analysis: bool
    source_notes: tuple[ObsidianGraphProjectionSourceNote, ...]
    source_edges: tuple[ObsidianGraphProjectionSourceEdge, ...]
    traversal_requests: tuple[()]
    lineage_requests: tuple[()]
    previous_projection: None


# protocol-contract: structural-seam
class NativeGraphComputeModule(NativeComputeContractModule, Protocol):
    """Native extension surface required by graph projection compute."""

    def compute_graph_json(self, payload: bytes) -> bytes:
        """Compute one strict graph projection request.

        Args:
            payload: Strict native graph compute request JSON.

        Returns:
            Strict graph compute result JSON.
        """


@dataclass(frozen=True, slots=True)
class NativeObsidianGraphProjectionComputeProvider(
    IObsidianGraphProjectionComputeProvider
):
    """Map typed relational-index rows through the native graph compute core."""

    native_module: NativeGraphComputeModule

    def compute(
        self,
        notes: tuple[ObsidianGraphProjectionSourceNote, ...],
        edges: tuple[ObsidianGraphProjectionSourceEdge, ...],
        batch_size: int,
    ) -> ObsidianGraphProjectionSourceSnapshot:
        """Return the native-computed projection in the existing source snapshot DTO.

        Args:
            notes: Lightweight note rows loaded by the Python repository boundary.
            edges: Lightweight edge rows loaded by the Python repository boundary.
            batch_size: Maximum nodes and edges per projection write batch.

        Returns:
            Existing immutable projection source snapshot.

        Raises:
            ValueError: If the native result violates the graph compute wire contract.
        """
        request: _GraphComputeWire = {
            "contract_version": 1,
            "graph_compute_version": _NATIVE_GRAPH_COMPUTE_VERSION,
            "batch_size": batch_size,
            "include_batches": False,
            "include_analysis": False,
            "source_notes": notes,
            "source_edges": edges,
            "traversal_requests": (),
            "lineage_requests": (),
            "previous_projection": None,
        }
        encoded = self.native_module.compute_graph_json(dumps_json(request))
        return _decode_snapshot(loads_json(encoded))


def create_native_obsidian_graph_projection_compute_provider() -> (
    NativeObsidianGraphProjectionComputeProvider
):
    """Create the fail-closed graph compute provider over the shared native module.

    Returns:
        Native graph projection compute provider.
    """
    module = cast(NativeGraphComputeModule, load_native_compute_module())
    return NativeObsidianGraphProjectionComputeProvider(module)


def _decode_snapshot(value: JSONValue) -> ObsidianGraphProjectionSourceSnapshot:
    """Decode snapshot.

    Returns:
        Decoded snapshot.
    """
    root = _object(value, "root")
    projection = _projection(_object(root.get("projection"), "projection"))
    issues = tuple(
        _issue(raw_issue) for raw_issue in _array(root.get("issues"), "issues")
    )
    metrics = _metrics(_object(root.get("metrics"), "metrics"))
    return ObsidianGraphProjectionSourceSnapshot(
        projection=projection,
        issues=issues,
        metrics=metrics,
    )


def _projection(value: dict[str, JSONValue]) -> ObsidianGraphProjection:
    """Decode projected nodes and edges from the native wire object.

    Args:
        value: Raw ``projection`` wire object.

    Returns:
        Typed immutable graph projection.
    """
    nodes = tuple(_node(item) for item in _array(value.get("nodes"), "nodes"))
    edges = tuple(_projected_edge(item) for item in _array(value.get("edges"), "edges"))
    return ObsidianGraphProjection(nodes=nodes, edges=edges)


def _node(value: JSONValue) -> ObsidianGraphProjectionNode:
    """Decode one projected node from the native wire payload.

    Args:
        value: Raw projected node JSON value.

    Returns:
        Typed projected graph node.
    """
    node = _object(value, "node")
    project = node.get("project")
    if project is not None and not isinstance(project, str):
        raise ValueError("NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR: invalid project")
    try:
        alexandria_type = AlexandriaNoteType(_text(node, "alexandria_type"))
    except ValueError as exc:
        raise ValueError(
            "NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR: invalid alexandria type"
        ) from exc
    return ObsidianGraphProjectionNode(
        note_id=_text(node, "note_id"),
        relative_path=_text(node, "relative_path"),
        alexandria_type=alexandria_type,
        title=_text(node, "title"),
        status=_text(node, "status"),
        project=project,
    )


def _projected_edge(value: JSONValue) -> ObsidianGraphProjectionEdge:
    """Decode one projected edge from the native wire payload.

    Args:
        value: Raw projected edge JSON value.

    Returns:
        Typed projected graph edge.
    """
    edge = _object(value, "edge")
    try:
        relation = ObsidianRelationType(_text(edge, "relation"))
        source_kind = ObsidianEdgeSourceKind(_text(edge, "source_kind"))
    except ValueError as exc:
        raise ValueError(
            "NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR: invalid edge enum"
        ) from exc
    confidence = _float(edge, "confidence")
    return ObsidianGraphProjectionEdge(
        edge_id=_text(edge, "edge_id"),
        source_note_id=_text(edge, "source_note_id"),
        source_path=_text(edge, "source_path"),
        target_note_id=_text(edge, "target_note_id"),
        target_path=_text(edge, "target_path"),
        relation=relation,
        confidence=confidence,
        source_kind=source_kind,
    )


def _issue(value: JSONValue) -> ObsidianGraphProjectionIssue:
    """Decode one non-fatal projection source issue from the native wire payload.

    Args:
        value: Raw projection issue JSON value.

    Returns:
        Typed projection source issue.
    """
    issue = _object(value, "issue")
    try:
        code = ObsidianGraphProjectionIssueCode(_text(issue, "code"))
    except ValueError as exc:
        raise ValueError(
            "NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR: invalid issue code"
        ) from exc
    note_id = _optional_text(issue, "note_id")
    edge_id = _optional_text(issue, "edge_id")
    detail = _optional_text(issue, "detail")
    return ObsidianGraphProjectionIssue(
        code=code,
        relative_path=_text(issue, "relative_path"),
        note_id=note_id,
        edge_id=edge_id,
        detail=detail,
    )


def _metrics(value: dict[str, JSONValue]) -> ObsidianGraphProjectionSourceMetrics:
    """Decode projection source scan metrics from the native wire object.

    Args:
        value: Raw ``metrics`` wire object.

    Returns:
        Typed projection source metrics.
    """
    return ObsidianGraphProjectionSourceMetrics(
        scanned=_int(value, "scanned"),
        indexed=_int(value, "indexed"),
        skipped=_int(value, "skipped"),
        errors=_int(value, "errors"),
    )


def _text(value: dict[str, JSONValue], key: str) -> str:
    """Read one required non-empty text field from the decoded wire object."""
    return wire_required_text(value, key, "NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR")


def _optional_text(value: dict[str, JSONValue], key: str) -> str | None:
    """Read an optional nullable text field from the decoded wire object.

    Args:
        value: Decoded wire mapping.
        key: Field name to inspect.

    Returns:
        String field value, or None when absent/null.
    """
    raw = value.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR: invalid {key}")
    return raw


def _int(value: dict[str, JSONValue], key: str) -> int:
    """Read one required non-negative integer field from the decoded wire object."""
    return wire_integer(value, key, "NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR")


def _float(value: dict[str, JSONValue], key: str) -> float:
    """Read one finite float field from the decoded wire object.

    Args:
        value: Decoded wire mapping.
        key: Field name to inspect.

    Returns:
        Validated finite floating-point number.
    """
    raw = value.get(key)
    if not isinstance(raw, float) or not (float("-inf") < raw < float("inf")):
        raise ValueError(f"NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR: invalid {key}")
    return raw


def _object(value: JSONValue | None, field: str) -> dict[str, JSONValue]:
    """Narrow one decoded wire value to a JSON object."""
    return wire_object(value, field, "NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR")


def _array(value: JSONValue | None, field: str) -> list[JSONValue]:
    """Narrow one decoded wire value to a JSON array."""
    return wire_array(value, field, "NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR")
