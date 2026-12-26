"""Shared native Markdown chunk adapter contracts."""

from __future__ import annotations

import pytest

from app.shared.search.native_markdown_text_chunking import NativeMarkdownTextChunker


class _DriftedChunkingModule:
    def compute_contract_version(self) -> int:
        return 1

    def chunk_markdown_batch_json(self, payload: bytes) -> bytes:
        del payload
        return b'{"contract_version":1,"chunking_version":2,"results":[]}'


def test_native_chunker_fails_closed_on_contract_drift() -> None:
    with pytest.raises(ValueError, match="NATIVE_MARKDOWN_CHUNKING_OUTPUT_ERROR"):
        NativeMarkdownTextChunker(_DriftedChunkingModule()).split(
            title="Fallback",
            content="",
            max_chars=1400,
            overlap_chars=160,
        )
