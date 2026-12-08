"""Typed callbacks shared by maintenance dead-letter owners."""

from collections.abc import Awaitable, Callable

from app.shared.types.extra_types import JSONObject

ArchiveWriter = Callable[[str, JSONObject], Awaitable[bool]]
ArchiveReader = Callable[[str], Awaitable[JSONObject | None]]
