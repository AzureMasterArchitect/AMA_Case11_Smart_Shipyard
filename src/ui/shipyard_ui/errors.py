"""Error bodies returned by the BFF (Specification/06-interfaces.md section 1.3).

Every error is an ``ErrorResponse``. Downstream ``4xx`` bodies are passed through unchanged
(``PassthroughError``); everything else is mapped to an ``ApiError``.
"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from shipyard_common.contracts import ErrorResponse
from shipyard_common.telemetry import current_trace_id

STATUS_CODES: dict[int, str] = {
    400: "INVALID_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    502: "UPSTREAM_ERROR",
    504: "UPSTREAM_TIMEOUT",
}


def code_for_status(status: int) -> str:
    if status in STATUS_CODES:
        return STATUS_CODES[status]
    return "INVALID_REQUEST" if 400 <= status < 500 else "INTERNAL"


class ApiError(Exception):
    """An error returned to the SPA as an ``ErrorResponse``."""

    def __init__(
        self,
        status: int,
        error: str,
        message: str,
        details: list[str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.details = details or []
        self.headers = headers


class PassthroughError(Exception):
    """A downstream ``4xx`` response that is returned to the SPA unchanged (06 section 4.1).

    Downstream services answer with an ``ErrorResponse``; that body is passed through byte for byte.
    Any other body (for example a platform error page) is wrapped in an ``ErrorResponse`` with the same
    status, so the SPA always receives the documented error shape.
    """

    def __init__(self, name: str, response: httpx.Response) -> None:
        super().__init__(f"{name} returned HTTP {response.status_code}")
        self.name = name
        self.status = response.status_code
        self.body = response.content
        self.is_error_response = upstream_error_summary(response) is not None


def error_body(error: str, message: str, details: list[str] | None = None) -> dict[str, Any]:
    return ErrorResponse(error=error, message=message, details=details or [], trace_id=current_trace_id()).dump()


def error_response(
    status: int, error: str, message: str, details: list[str] | None = None, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(error_body(error, message, details), status_code=status, headers=headers)


def api_error_response(exc: ApiError) -> JSONResponse:
    return error_response(exc.status, exc.error, exc.message, exc.details, exc.headers)


def passthrough_response(exc: PassthroughError) -> Response:
    if exc.is_error_response:
        return Response(content=exc.body, status_code=exc.status, media_type="application/json")
    snippet = exc.body[:300].decode("utf-8", errors="replace").strip()
    return error_response(
        exc.status,
        code_for_status(exc.status),
        f"{exc.name} rejected the request (HTTP {exc.status})",
        [snippet] if snippet else [],
    )


def validation_details(exc: ValidationError | Any) -> list[str]:
    """``loc: message`` lines for the ``details`` of a ``400 INVALID_REQUEST``."""
    lines = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()) if part != "body")
        lines.append(f"{loc}: {err.get('msg', 'invalid')}" if loc else str(err.get("msg", "invalid")))
    return lines[:20]


def upstream_error_summary(response: httpx.Response) -> str | None:
    """``ERROR: message`` of a downstream ``ErrorResponse`` body, if the body is one."""
    try:
        body = ErrorResponse.model_validate_json(response.content)
    except ValidationError:
        return None
    return f"{body.error}: {body.message}"
