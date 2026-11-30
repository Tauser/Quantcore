"""FastAPI composition root and public HTTP contracts."""

from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from quantcore.logging import create_logger
from quantcore.settings import Settings

_API_PREFIX = "/api/v1"
_HTTP_ERRORS = {
    404: ("not_found", "Resource not found"),
    405: ("method_not_allowed", "Method not allowed"),
}
_INTERNAL_ERROR = ("internal_error", "Internal server error")


class HealthResponse(BaseModel):
    """Process liveness."""

    status: Literal["ok"] = "ok"


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


def _error_response(
    status_code: int, error: tuple[str, str], *, headers: dict[str, str] | None = None
) -> JSONResponse:
    code, message = error
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status_code, headers=headers)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the HTTP app using explicit settings or the process environment."""
    config = settings if settings is not None else Settings.from_env()
    logger = create_logger(config.log_level)

    app = FastAPI(
        title="QuantCore",
        version="1.0.0",
        openapi_url=f"{_API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
    )

    @app.middleware("http")
    async def handle_unexpected_error(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            return await call_next(request)
        except Exception:
            logger.error("http_internal_error")
            return _error_response(500, _INTERNAL_ERROR)

    @app.exception_handler(HTTPException)
    async def handle_http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code >= 500:
            return _error_response(exc.status_code, _INTERNAL_ERROR)
        headers = None
        if exc.status_code == 405 and exc.headers:
            headers = {key: value for key, value in exc.headers.items() if key.lower() == "allow"}
        error = _HTTP_ERRORS.get(exc.status_code, ("http_error", "Request could not be processed"))
        return _error_response(exc.status_code, error, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def handle_invalid_request(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(422, ("invalid_request", "Request validation failed"))

    @app.get(
        f"{_API_PREFIX}/health",
        responses={500: {"model": ErrorResponse, "description": "Internal server error"}},
    )
    async def health() -> HealthResponse:
        return HealthResponse()

    logger.info("api_initialized")
    return app
