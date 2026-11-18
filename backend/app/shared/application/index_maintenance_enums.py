"""Enums for rebuildable index maintenance coordination."""

from enum import StrEnum


class IndexLeaseMode(StrEnum):
    """Mode for a local and cross-process index lease."""

    EXCLUSIVE = "exclusive"
    SHARED = "shared"
