"""HTTP response construction helpers."""

from __future__ import annotations

from collections.abc import Mapping

from fastapi.responses import Response


def json_response(
    payload: bytes | str,
    status_code: int,
    headers: Mapping[str, str] | None,
) -> Response:
    """Wrap serialized JSON bytes into an application/json Response."""
    return Response(
        content=payload,
        status_code=status_code,
        media_type="application/json",
        headers=headers,
    )
