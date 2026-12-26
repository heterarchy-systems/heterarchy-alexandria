"""Fail-closed native extension loader contracts."""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
    load_native_retrieval_kernel_module,
)


class _CompatibleModule(ModuleType):
    def compute_contract_version(self) -> int:
        return 2

    def retrieval_hybrid_candidate_limit(self, limit: int) -> int:
        return limit

    def retrieval_merge_hybrid_indices(
        self,
        fts_context_ids: list[str],
        vector_context_ids: list[str],
        limit: int,
    ) -> list[tuple[str, int, int | None, int | None, float]]:
        del fts_context_ids, vector_context_ids, limit
        return []

    def retrieval_rank_best_indices(
        self,
        candidates: list[tuple[str, float]],
        limit: int,
    ) -> list[tuple[int, float]]:
        del candidates, limit
        return []

    def retrieval_plan_stitched_chunks(
        self,
        candidates: list[tuple[int, int | None, int | None, bool, bool]],
        byte_budget: int,
        record_budget: int,
        max_chunks_per_context: int,
        max_context_byte_share_pct: int,
    ) -> list[tuple[bool, bool, bool]]:
        del (
            candidates,
            byte_budget,
            record_budget,
            max_chunks_per_context,
            max_context_byte_share_pct,
        )
        return []


class _IncompatibleModule(_CompatibleModule):
    def compute_contract_version(self) -> int:
        return 1


def test_loader_accepts_the_exact_compute_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY", raising=False)
    module = _CompatibleModule("heterarchy_alexandria_native")
    monkeypatch.setitem(sys.modules, "heterarchy_alexandria_native", module)

    loaded = load_native_retrieval_kernel_module()
    provider = create_native_context_retrieval_kernel_provider()

    assert loaded is module
    assert provider.native_module is module


def test_loader_rejects_incompatible_compute_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY", raising=False)
    module = _IncompatibleModule("heterarchy_alexandria_native")
    monkeypatch.setitem(sys.modules, "heterarchy_alexandria_native", module)

    with pytest.raises(RuntimeError, match="NATIVE_COMPUTE_CONTRACT_ERROR"):
        load_native_retrieval_kernel_module()


def test_loader_has_no_python_fallback_when_extension_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY", raising=False)
    monkeypatch.delitem(sys.modules, "heterarchy_alexandria_native", raising=False)

    with pytest.raises(RuntimeError, match="NATIVE_COMPUTE_UNAVAILABLE"):
        load_native_retrieval_kernel_module()


def test_loader_caches_validated_module_until_sys_modules_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _CountingModule(_CompatibleModule):
        def __init__(self, name: str) -> None:
            super().__init__(name)
            self.version_checks = 0

        def compute_contract_version(self) -> int:
            self.version_checks += 1
            return super().compute_contract_version()

    monkeypatch.delenv("HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY", raising=False)
    first = _CountingModule("heterarchy_alexandria_native")
    monkeypatch.setitem(sys.modules, "heterarchy_alexandria_native", first)

    assert load_native_retrieval_kernel_module() is first
    assert load_native_retrieval_kernel_module() is first
    assert first.version_checks == 1

    second = _CountingModule("heterarchy_alexandria_native")
    monkeypatch.setitem(sys.modules, "heterarchy_alexandria_native", second)
    assert load_native_retrieval_kernel_module() is second
    assert second.version_checks == 1
