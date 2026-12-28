"""Fail-closed native extension loader contracts."""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

from app.memory.infrastructure.providers.native_extension_loader import (
    load_native_retrieval_kernel_module,
)


class _IncompatibleModule(ModuleType):
    def compute_contract_version(self) -> int:
        return 2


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
