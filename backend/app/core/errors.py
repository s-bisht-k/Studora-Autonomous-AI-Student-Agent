"""One error envelope for every failure. Never leaks stack traces, SQL or paths."""

from __future__ import annotations

from typing import Any, cast

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    410: "GONE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
}


class AppError(Exception):
    """A deliberate, client-safe error."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def current_request_id() -> str:
    """Request id bound by the request-id middleware, or an empty string."""
    return str(structlog.contextvars.get_contextvars().get("request_id", ""))


def error_body(
    code: str, message: str, details: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Build the standard envelope."""
    error: dict[str, Any] = {"code": code, "message": message, "request_id": current_request_id()}
    if details:
        error["details"] = details
    return {"error": error}


def internal_error_response() -> JSONResponse:
    """Generic 500 response. Used by the middleware and the fallback handler."""
    return JSONResponse(
        error_body("INTERNAL_ERROR", "Something went wrong. Quote the request id to support."),
        status_code=500,
    )


async def _app_error(_request: Request, exc: Exception) -> JSONResponse:
    exc = cast(AppError, exc)
    return JSONResponse(error_body(exc.code, exc.message, exc.details), status_code=exc.status_code)


async def _http_error(_request: Request, exc: Exception) -> JSONResponse:
    exc = cast(StarletteHTTPException, exc)
    code = _STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
    message = "Resource not found." if exc.status_code == 404 else "Request could not be completed."
    return JSONResponse(error_body(code, message), status_code=exc.status_code, headers=exc.headers)


async def _validation_error(_request: Request, exc: Exception) -> JSONResponse:
    exc = cast(RequestValidationError, exc)
    # Report where and why, never the submitted value (it may be a secret or PII).
    details = [
        {"field": ".".join(str(p) for p in e["loc"]), "issue": e["msg"], "type": e["type"]}
        for e in exc.errors()
    ]
    return JSONResponse(
        error_body("VALIDATION_ERROR", "Request validation failed.", details), status_code=422
    )


async def _unhandled(_request: Request, _exc: Exception) -> JSONResponse:
    structlog.get_logger("app.errors").error("unhandled_exception", exc_info=True)
    return internal_error_response()


async def _db_error(_request: Request, exc: Exception) -> JSONResponse:
    """A statement cut off by DB_STATEMENT_TIMEOUT_MS is a 503 the client may retry, not a bug."""
    exc = cast(DBAPIError, exc)
    if type(exc.orig).__name__.endswith("QueryCanceledError") or "statement timeout" in str(
        exc.orig
    ):
        structlog.get_logger("app.errors").warning("db_statement_timeout")
        return JSONResponse(
            error_body("QUERY_TIMEOUT", "The request took too long. Please try a narrower search."),
            status_code=503,
            headers={"Retry-After": "5"},
        )
    structlog.get_logger("app.errors").error("unhandled_exception", exc_info=True)
    return internal_error_response()


def register_error_handlers(app: FastAPI) -> None:
    """Install the global exception handlers."""
    app.add_exception_handler(AppError, _app_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(DBAPIError, _db_error)
    app.add_exception_handler(Exception, _unhandled)
