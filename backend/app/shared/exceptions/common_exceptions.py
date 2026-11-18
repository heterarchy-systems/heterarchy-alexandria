from __future__ import annotations


class BoundaryValidationError(RuntimeError):
    """Raised when a shared boundary contract value is invalid."""


class IndexMaintenanceConflictError(RuntimeError):
    """Raised when another expensive index maintenance operation is active."""


__all__ = [
    "BoundaryValidationError",
    "IndexMaintenanceConflictError",
]
