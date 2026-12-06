"""Temporal perspective enum for canonical frontmatter Context recall."""

from __future__ import annotations

from enum import StrEnum


class MemoryTemporalRecallMode(StrEnum):
    """Temporal perspective applied to Context recall results."""

    CURRENT = "CURRENT"
    HISTORICAL = "HISTORICAL"
    ALL = "ALL"
