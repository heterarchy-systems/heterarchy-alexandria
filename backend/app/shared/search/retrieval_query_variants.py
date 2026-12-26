"""Focused lexical query variants for bounded retrieval fallback."""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Final

from app.shared.utils.text_metrics import extract_word_tokens

_QUERY_SEGMENT_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[,;\n.!?。]+")


MAX_FTS_TOKEN_COUNT = 32
MAX_FTS_TOKEN_LENGTH = 64


def bounded_fts_tokens(query: str) -> list[str]:
    """Use the same token limits for the PostgreSQL query and its evidence check."""
    return [
        token[:MAX_FTS_TOKEN_LENGTH]
        for token in extract_word_tokens(query)[:MAX_FTS_TOKEN_COUNT]
    ]


def focused_tokens(query: str, stop_tokens: Collection[str]) -> tuple[str, ...]:
    """Return significant words without changing their spelling or order."""
    return tuple(
        token
        for token in extract_word_tokens(query)
        if len(token) > 1 and token.casefold() not in stop_tokens
    )


def focused_query_variants(
    query: str,
    stop_tokens: Collection[str],
    max_variants: int,
) -> tuple[str, ...]:
    """Return broad-to-focused lexical variants for one natural-language query."""
    variants: list[str] = []
    _append_variant(variants, query)
    for segment in _QUERY_SEGMENT_SPLIT_RE.split(query):
        tokens = focused_tokens(segment, stop_tokens)
        _append_token_variant(variants, tokens)
        for window_size in (4, 3, 2):
            if len(tokens) <= window_size:
                continue
            _append_token_variant(variants, tokens[:window_size])
            _append_token_variant(variants, tokens[-window_size:])
            for start in range(1, len(tokens) - window_size):
                _append_token_variant(
                    variants,
                    tokens[start : start + window_size],
                )
                if len(variants) >= max_variants:
                    break
            if len(variants) >= max_variants:
                break
        if len(variants) >= max_variants:
            break
    return tuple(variants[:max_variants])


def _append_token_variant(variants: list[str], tokens: tuple[str, ...]) -> None:
    if tokens:
        _append_variant(variants, " ".join(tokens))


def _append_variant(variants: list[str], query: str) -> None:
    normalized = " ".join(query.split())
    if normalized and normalized not in variants:
        variants.append(normalized)
