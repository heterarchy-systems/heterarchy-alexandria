"""Shared text hashing and lightweight token counting helpers."""

from __future__ import annotations

import re
from typing import Final

_WORD_TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(r"\w+")


def extract_word_tokens(text: str) -> list[str]:
    """Return the ordered word tokens of a text."""
    return _WORD_TOKEN_PATTERN.findall(text)


def count_word_tokens(text: str) -> int:
    """Return the number of word tokens in a text."""
    return len(extract_word_tokens(text))
