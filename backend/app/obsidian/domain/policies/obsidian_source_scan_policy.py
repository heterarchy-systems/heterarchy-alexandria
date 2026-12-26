"""Shared bounds for canonical Obsidian source scans."""

from __future__ import annotations

# Ceiling rationale: the live vault measured 2026-12-02 holds 4,308 managed
# notes, 5,459 entries and 37 MiB in total (largest file 0.21 MiB). The limits
# below keep roughly 4-5x headroom above that. A bounded snapshot is kept
# because full-snapshot reads must stay memory-bounded. Redesign trigger: raise
# these again, or stream the scan, when the vault approaches these bounds.
DEFAULT_SOURCE_SCAN_LIMIT = 20_000
DEFAULT_SOURCE_SCAN_MAX_ENTRIES = 40_000
DEFAULT_SOURCE_SCAN_MAX_TOTAL_BYTES = 256 * 1024 * 1024
DEFAULT_SOURCE_SCAN_MAX_FILE_BYTES = 8 * 1024 * 1024
DEFAULT_SOURCE_SCAN_MAX_ERRORS = 32
