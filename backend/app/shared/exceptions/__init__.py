"""Shared backend exception catalog."""

from .common_exceptions import (
    BoundaryValidationError,
)
from .exception_decorators import router_exception_status
from .memory_compact_exceptions import (
    MemoryCompactDomainError,
    MemoryCompactNotFoundError,
    MemoryCompactValidationError,
)
from .memory_context_exceptions import (
    MemoryContextDomainError,
    MemoryContextNotFoundError,
    MemoryContextValidationError,
)
from .obsidian_exceptions import (
    ObsidianDomainError,
    ObsidianGraphUnavailableError,
    ObsidianIndexWriteError,
    ObsidianNotFoundError,
    ObsidianStoredProjectionError,
    ObsidianValidationError,
)
from .route_exceptions import (
    CONTEXT_ROUTE_EXCEPTION_MAPPING,
    MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING,
    OBSIDIAN_ROUTE_EXCEPTION_MAPPING,
)

__all__ = [
    "CONTEXT_ROUTE_EXCEPTION_MAPPING",
    "MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING",
    "OBSIDIAN_ROUTE_EXCEPTION_MAPPING",
    "BoundaryValidationError",
    "MemoryCompactDomainError",
    "MemoryCompactNotFoundError",
    "MemoryCompactValidationError",
    "MemoryContextDomainError",
    "MemoryContextNotFoundError",
    "MemoryContextValidationError",
    "ObsidianDomainError",
    "ObsidianGraphUnavailableError",
    "ObsidianIndexWriteError",
    "ObsidianNotFoundError",
    "ObsidianStoredProjectionError",
    "ObsidianValidationError",
    "router_exception_status",
]
