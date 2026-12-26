"""Typed Python adapter for the Rust knowledge compile-plan authority."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypedDict, cast

from pydantic import TypeAdapter
from typing_extensions import TypedDict as ClosedTypedDict

from app.shared.infrastructure.native_compute.native_compute_extension import (
    NativeComputeContractModule,
    load_native_compute_module,
)
from app.shared.serialization.orjson_codec import dumps_json, loads_json
from app.shared.types.extra_types import JSONValue

COMPILE_PLAN_CONTRACT_VERSION = 3
COMPILE_PLAN_COMPILER_VERSION = 3


class NativeCompilePlanModule(NativeComputeContractModule, Protocol):
    """Native extension surface required by compile planning."""

    def compile_plan_json(self, payload: bytes) -> bytes:
        """Compile one deterministic plan from the strict JSON request."""


class CompilePolicyWire(ClosedTypedDict, closed=True):
    chunk_max_chars: int
    chunk_overlap_chars: int
    embedding_fingerprint_key: str


class CompileContextIdentityWire(ClosedTypedDict, closed=True):
    scope: str | None
    project: str | None
    workspace_id: str | None
    agent_id: str | None
    user_id: str | None
    session_id: str | None
    content_hash: str | None
    visibility: str | None
    publication: tuple[str | None, ...]


class CompileManifestCandidateWire(ClosedTypedDict, closed=True):
    note_id: str
    relative_path: str
    canonical_relative_path: str
    is_context: bool
    identity: CompileContextIdentityWire
    supersedes_context_id: str | None
    superseded_by_context_id: str | None


class CompileDocumentWire(ClosedTypedDict, closed=True):
    relative_path: str
    note_id: str
    title: str
    alexandria_type: str
    status: str
    aliases: list[str]
    source_hash: str
    chunk_hashes: list[str]
    edges: list[CompileEdgeWire]
    manifest_candidate: CompileManifestCandidateWire | None


class CompileEdgeWire(ClosedTypedDict, closed=True):
    edge_id: str
    target_note_id: str | None
    target_path: str


class _CurrentSourceSnapshotWire(TypedDict):
    documents: list[CompileDocumentWire]


class PreviousDocumentStateWire(ClosedTypedDict, closed=True):
    note_id: str
    relative_path: str
    source_hash: str
    chunk_hashes: list[str]
    edge_ids: list[str]


class PreviousCompilationSnapshotWire(ClosedTypedDict, closed=True):
    embedding_fingerprint_key: str
    documents: list[PreviousDocumentStateWire]


class _CompilePlanRequestWire(TypedDict):
    contract_version: int
    policy: CompilePolicyWire
    current: _CurrentSourceSnapshotWire
    previous: PreviousCompilationSnapshotWire


class _EmbeddingDocumentDeltaWire(TypedDict):
    action: str
    reason: str
    chunk_indexes: list[int]


class _CompileChunkPlanWire(TypedDict):
    content_hash: str
    action: str


class _CompileEdgePlanWire(TypedDict):
    edge_id: str
    action: str
    resolution: str
    target_note_id: str | None


class _CompileDocumentUpsertWire(TypedDict):
    relative_path: str
    note_id: str
    source_hash: str
    action: str
    manifest_accepted: bool
    chunks: list[_CompileChunkPlanWire]
    edges: list[_CompileEdgePlanWire]
    removed_edge_ids: list[str]
    embedding: _EmbeddingDocumentDeltaWire


class _CompileDocumentRemovalWire(TypedDict):
    note_id: str
    relative_path: str


class _CompileDiagnosticWire(TypedDict):
    relative_path: str
    context_id: str
    message: str


class CompilePlanResult(TypedDict):
    """Strict decoded native compile-plan result."""

    contract_version: int
    compiler_version: int
    policy_version: str
    upserts: list[_CompileDocumentUpsertWire]
    removals: list[_CompileDocumentRemovalWire]
    diagnostics: list[_CompileDiagnosticWire]
    plan_fingerprint: str


_PLAN_RESULT_ADAPTER: TypeAdapter[CompilePlanResult] = TypeAdapter(CompilePlanResult)


@dataclass(frozen=True, slots=True)
class NativeCompilePlanProvider:
    """Compile deterministic knowledge plans through the Rust authority."""

    native_module: NativeCompilePlanModule

    def compile(
        self,
        *,
        policy: CompilePolicyWire,
        current_documents: list[CompileDocumentWire],
        previous: PreviousCompilationSnapshotWire,
    ) -> CompilePlanResult:
        """Compile one plan for the submitted snapshots.

        Raises:
            ValueError: If the native output fails the strict wire contract.
        """
        request: _CompilePlanRequestWire = {
            "contract_version": COMPILE_PLAN_CONTRACT_VERSION,
            "policy": policy,
            "current": {"documents": current_documents},
            "previous": previous,
        }
        encoded = self.native_module.compile_plan_json(
            dumps_json(cast(JSONValue, request))
        )
        decoded = loads_json(encoded)
        result = _PLAN_RESULT_ADAPTER.validate_python(decoded)
        _validate_plan_invariants(result)
        return result


def _validate_plan_invariants(result: CompilePlanResult) -> None:
    """Reject native output that violates the compile-plan contract."""
    if result["contract_version"] != COMPILE_PLAN_CONTRACT_VERSION:
        raise ValueError("NATIVE_COMPILE_PLAN_OUTPUT_ERROR: invalid contract version")
    if result["compiler_version"] != COMPILE_PLAN_COMPILER_VERSION:
        raise ValueError("NATIVE_COMPILE_PLAN_OUTPUT_ERROR: invalid compiler version")
    if not result["plan_fingerprint"]:
        raise ValueError("NATIVE_COMPILE_PLAN_OUTPUT_ERROR: missing plan fingerprint")
    upsert_paths = [upsert["relative_path"] for upsert in result["upserts"]]
    if upsert_paths != sorted(upsert_paths):
        raise ValueError("NATIVE_COMPILE_PLAN_OUTPUT_ERROR: unsorted upserts")
    removal_paths = [removal["relative_path"] for removal in result["removals"]]
    if removal_paths != sorted(removal_paths):
        raise ValueError("NATIVE_COMPILE_PLAN_OUTPUT_ERROR: unsorted removals")
    overlap = set(upsert_paths) & set(removal_paths)
    if overlap:
        raise ValueError(
            f"NATIVE_COMPILE_PLAN_OUTPUT_ERROR: path is both upsert and removal: {overlap}"
        )


def create_native_compile_plan_provider() -> NativeCompilePlanProvider:
    """Create the compile-plan provider bound to the native compute module.

    Raises:
        RuntimeError: If the extension is missing or contract-incompatible.
    """
    module = cast(
        NativeCompilePlanModule,
        load_native_compute_module(),
    )
    return NativeCompilePlanProvider(native_module=module)
