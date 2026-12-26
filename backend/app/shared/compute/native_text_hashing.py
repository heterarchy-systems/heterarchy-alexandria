"""Canonical UTF-8 SHA-256 text hashing through the native compute extension."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, cast

from app.shared.infrastructure.native_compute.native_compute_extension import (
    NativeComputeContractModule,
    load_native_compute_module,
)


# protocol-contract: structural-seam
class NativeHashComputeModule(NativeComputeContractModule, Protocol):
    """Native extension surface required by canonical text hashing."""

    def sha256_texts(self, texts: Sequence[str]) -> list[str]:
        """Return lowercase hexadecimal digests in input order."""


def hash_text(text: str) -> str:
    """Return the canonical SHA-256 digest for one UTF-8 text value."""
    return hash_texts((text,))[0]


def hash_texts(texts: tuple[str, ...]) -> tuple[str, ...]:
    """Return canonical SHA-256 digests in input order."""
    module = cast(NativeHashComputeModule, load_native_compute_module())
    return tuple(module.sha256_texts(texts))
