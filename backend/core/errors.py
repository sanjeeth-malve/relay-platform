"""Domain exceptions and standardized FastAPI error envelope handlers."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.schemas.shared.errors import ErrorDetail, ErrorEnvelope

_STATUS_TO_CODE: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "RESOURCE_NOT_FOUND",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMIT_EXCEEDED",
    500: "INTERNAL_SERVER_ERROR",
    501: "NOT_IMPLEMENTED",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}


class RelayError(Exception):
    """Base domain exception producing the standard API error envelope."""

    status_code: int = 500
    code: str = "INTERNAL_SERVER_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}


class BadRequestError(RelayError):
    status_code = 400
    code = "BAD_REQUEST"


class UnauthorizedError(RelayError):
    status_code = 401
    code = "UNAUTHORIZED"


class ForbiddenError(RelayError):
    status_code = 403
    code = "FORBIDDEN"


class NotFoundError(RelayError):
    status_code = 404
    code = "RESOURCE_NOT_FOUND"


class ConflictError(RelayError):
    status_code = 409
    code = "CONFLICT"


class ValidationError(RelayError):
    status_code = 422
    code = "VALIDATION_ERROR"


class RateLimitError(RelayError):
    status_code = 429
    code = "RATE_LIMIT_EXCEEDED"


class InternalServerError(RelayError):
    status_code = 500
    code = "INTERNAL_SERVER_ERROR"


class NotImplementedError_(RelayError):
    status_code = 501
    code = "NOT_IMPLEMENTED"


class BadGatewayError(RelayError):
    status_code = 502
    code = "BAD_GATEWAY"


class ServiceUnavailableError(RelayError):
    status_code = 503
    code = "SERVICE_UNAVAILABLE"


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(error=ErrorDetail(code=code, message=message, details=details or {}))
    return JSONResponse(status_code=status_code, content=envelope.model_dump(mode="json"))


async def _handle_relay_error(_request: Request, exc: RelayError) -> JSONResponse:
    return _error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


async def _handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    sanitized_errors: list[dict[str, Any]] = []
    for err in exc.errors():
        cleaned = dict(err)
        cleaned.pop("input", None)
        ctx = cleaned.get("ctx")
        if isinstance(ctx, dict):
            cleaned["ctx"] = {
                k: str(v) if isinstance(v, BaseException) else v for k, v in ctx.items()
            }
        sanitized_errors.append(cleaned)
    return _error_response(
        status_code=422,
        code="VALIDATION_ERROR",
        message="Request validation failed.",
        details={"errors": sanitized_errors},
    )


async def _handle_http_exception(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _STATUS_TO_CODE.get(exc.status_code, f"HTTP_{exc.status_code}")
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    details = exc.detail if isinstance(exc.detail, dict) else {}
    return _error_response(
        status_code=exc.status_code,
        code=code,
        message=message,
        details=details,
    )


async def _handle_unexpected_error(request: Request, _exc: Exception) -> JSONResponse:
    response = _error_response(
        status_code=500,
        code="INTERNAL_SERVER_ERROR",
        message="An unexpected internal error occurred.",
    )
    origin = request.headers.get("origin")
    allowed_origins = getattr(request.app.state, "cors_origins", ())
    if origin and origin != "*" and origin in allowed_origins:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Expose-Headers"] = "X-Request-ID, Content-Disposition"
    request_id = getattr(request.state, "request_id", None)
    if isinstance(request_id, str) and request_id:
        response.headers.setdefault("X-Request-ID", request_id)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def register_error_handlers(app: FastAPI) -> None:
    """Register global exception handlers for the standard JSON error envelope."""
    app.add_exception_handler(RelayError, _handle_relay_error)  # type: ignore[arg-type]
    app.add_exception_handler(
        RequestValidationError,
        _handle_validation_error,  # type: ignore[arg-type]
    )
    app.add_exception_handler(
        StarletteHTTPException,
        _handle_http_exception,  # type: ignore[arg-type]
    )
    app.add_exception_handler(Exception, _handle_unexpected_error)
