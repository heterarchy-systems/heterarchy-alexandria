"""Canonical first Markdown chunk for exact and historical source evidence."""

from typing import Annotated, Protocol, cast

from pydantic import Field, NonNegativeInt, TypeAdapter

from app.shared.infrastructure.native_compute.native_compute_extension import (
    NativeComputeContractModule,
    load_native_compute_module,
)

DEFAULT_SEARCH_CHUNK_MAX_CHARS = 1400
DEFAULT_SEARCH_CHUNK_OVERLAP_CHARS = 160

type FirstChunk = tuple[
    str, str, NonNegativeInt, Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
]
_FIRST_CHUNK = TypeAdapter(FirstChunk | None)


# protocol-contract: structural-seam
class NativeMarkdownChunkingModule(NativeComputeContractModule, Protocol):
    """First heading, content, word count and digest from the native chunker."""

    def first_markdown_chunk(
        self, title: str, content: str, max_chars: int
    ) -> FirstChunk | None:
        """Stop after the first nonempty chunk."""


def first_markdown_chunk(title: str, content: str) -> FirstChunk | None:
    """Read the first source chunk without serializing the whole document."""
    module = cast(NativeMarkdownChunkingModule, load_native_compute_module())
    result = module.first_markdown_chunk(title, content, DEFAULT_SEARCH_CHUNK_MAX_CHARS)
    return _FIRST_CHUNK.validate_python(result, strict=True)
