"""Pure payload construction and shaping for JSON log records."""

from __future__ import annotations

import logging
import traceback
from datetime import UTC, datetime

from app.platform.schemas.logging_schema import (
    JsonLogError,
    JsonLogHttpContext,
    JsonLogPayload,
    JsonLogServiceContext,
    JsonLogTraceContext,
)
from app.shared.types.extra_types import JSONObject
from app.shared.utils.logging import (
    LogRecordExtraReader,
    redact_sensitive_json_object,
    redact_sensitive_text,
)


def should_include_error_stack(app_env: str) -> bool:
    """Return whether stack traces are emitted in this environment."""
    return app_env.lower() in {"local", "stage", "prod"}


def build_error_payload(
    record: logging.LogRecord,
    include_stack: bool,
) -> JsonLogError | None:
    """Build the redacted error payload when the record carries an exception."""
    if not record.exc_info:
        return None

    exc_type, exc_value, exc_tb = record.exc_info
    stack = (
        "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        if include_stack
        else ""
    )
    return JsonLogError(
        type=None if exc_type is None else exc_type.__name__,
        message=None if exc_value is None else redact_sensitive_text(str(exc_value)),
        stack=redact_sensitive_text(stack) or "",
    )


def build_trace_context(extra_reader: LogRecordExtraReader) -> JsonLogTraceContext:
    """Build the trace context, falling back to the request id for correlation."""
    request_id = extra_reader.string("request_id")
    return JsonLogTraceContext(
        request_id=request_id,
        correlation_id=extra_reader.string("correlation_id") or request_id,
        trace_id=extra_reader.string("trace_id"),
    )


def build_log_payload(
    record: logging.LogRecord,
    service_context: JsonLogServiceContext,
    include_error_stack: bool,
) -> JsonLogPayload:
    """Create the redacted structured payload for one log record.

    ``include_error_stack`` follows the environment's stack-trace policy.
    """
    extra_reader = LogRecordExtraReader(record)
    return JsonLogPayload(
        ts=datetime.now(UTC).isoformat(timespec="milliseconds"),
        level=record.levelname,
        logger=record.name,
        event=extra_reader.string("event") or record.name,
        msg=redact_sensitive_text(record.getMessage()) or "",
        func=extra_reader.string("func") or record.funcName,
        duration_ms=extra_reader.float_value("duration_ms"),
        attributes=redact_sensitive_json_object(extra_reader.json_object("attributes")),
        service=service_context,
        trace=build_trace_context(extra_reader),
        http=JsonLogHttpContext(
            method=extra_reader.string("http_method"),
            path=extra_reader.string("path"),
            status_code=extra_reader.int_value("status_code"),
        ),
        error=build_error_payload(record=record, include_stack=include_error_stack),
    )


def flatten_log_payload(payload: JsonLogPayload) -> JSONObject:
    """Flatten the nested payload models into one flat log object."""
    return {
        **payload.model_dump(exclude={"service", "trace", "http"}),
        **payload.service.model_dump(),
        **payload.trace.model_dump(),
        "http_method": payload.http.method,
        "path": payload.http.path,
        "status_code": payload.http.status_code,
    }
