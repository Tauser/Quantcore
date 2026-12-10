"""FastAPI composition root of the loopback, read-only API."""

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from quantcore.api.errors import ApiError, ErrorDetail, ErrorResponse
from quantcore.api.indicators import build_indicator_router
from quantcore.api.market import build_market_router
from quantcore.api.metrics import Metrics
from quantcore.api.regimes import build_regime_router
from quantcore.api.routes import HealthResponse, build_router
from quantcore.api.security import (
    TokenBucket,
    check_loopback,
    check_token,
    request_id,
)
from quantcore.api.site import SECURITY_HEADERS, load_site
from quantcore.api.sources import Sources
from quantcore.api.stream import build_stream_router
from quantcore.logging import create_logger
from quantcore.market_data.live_view import LiveMarket
from quantcore.settings import Settings

_API_PREFIX = "/api/v1"
_HTTP_ERRORS = {
    404: ("not_found", "Resource not found"),
    405: ("method_not_allowed", "Method not allowed"),
}
_INTERNAL_ERROR = ("internal_error", "Internal server error")

__all__ = ["ErrorDetail", "ErrorResponse", "HealthResponse", "create_app"]


def _error_response(
    status_code: int, error: tuple[str, str], *, headers: dict[str, str] | None = None
) -> JSONResponse:
    code, message = error
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status_code, headers=headers)


def create_app(
    settings: Settings | None = None,
    *,
    poll_seconds: float = 1.0,
    market: LiveMarket | None = None,
) -> FastAPI:
    """Build the HTTP app using explicit settings or the process environment."""

    config = settings if settings is not None else Settings.from_env()
    logger = create_logger(config.log_level, config.api.log_dir)
    token = None if config.api.token is None else config.api.token.get_secret_value()
    sources = Sources(config.api)
    metrics = Metrics()
    bucket = TokenBucket(config.api.rate_per_second, config.api.burst)
    live = market if market is not None else LiveMarket(config.binance, logger)
    site = load_site(config.api.web_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await live.close()

    app = FastAPI(
        title="QuantCore",
        version="1.0.0",
        openapi_url=f"{_API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.perf_counter()
        rid = request_id(request.headers.get("x-request-id"))
        try:
            peer = request.client.host if request.client else None
            check_loopback(peer, request.headers.get("host", ""))
            page = site.get(request.url.path) if request.method in ("GET", "HEAD") else None
            if page is not None:
                # The panel's own files, which hold no data: no token and no rate budget.
                return Response(page[0], media_type=page[1], headers=SECURITY_HEADERS)
            # Authentication first: an unauthenticated caller cannot drain the limit that the
            # real client depends on.
            check_token(request.headers.get("authorization"), token)
            if not bucket.take():
                raise ApiError(429, "rate_limited", "too many requests")
            response = await call_next(request)
        except ApiError as exc:
            metrics.rejected[exc.code] += 1
            headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
            response = _error_response(exc.status, (exc.code, exc.message), headers=headers)
        except Exception:
            logger.error("http_internal_error", extra={"fields": {"request_id": rid}})
            response = _error_response(500, _INTERNAL_ERROR)
        elapsed = (time.perf_counter() - started) * 1000
        route = request.scope.get("route")
        label = getattr(route, "path", "unmatched")
        metrics.record(label, response.status_code, elapsed)
        response.headers["X-Request-ID"] = rid
        response.headers["Cache-Control"] = "no-store"
        # Method, route template and status only: never the query, the headers or a body.
        logger.info(
            "http_request",
            extra={
                "fields": {
                    "request_id": rid,
                    "method": request.method,
                    "route": label,
                    "status": response.status_code,
                    "ms": round(elapsed, 2),
                }
            },
        )
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(exc.status, (exc.code, exc.message))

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

    app.include_router(build_router(sources), prefix=_API_PREFIX)
    app.include_router(
        build_stream_router(sources, metrics, config.api.max_streams, poll_seconds),
        prefix=_API_PREFIX,
    )
    app.include_router(
        build_market_router(live, metrics, config.api.max_streams), prefix=_API_PREFIX
    )

    app.include_router(build_indicator_router(live), prefix=_API_PREFIX)
    app.include_router(build_regime_router(live), prefix=_API_PREFIX)

    @app.get(f"{_API_PREFIX}/metrics")
    def process_metrics() -> dict[str, object]:
        snapshot = metrics.snapshot(sources.data_dir)
        alerts = []
        if int(str(snapshot["disk_free_bytes"])) < 1_000_000_000:
            alerts.append("disk_free_below_1GB")
        if sources.paper is not None and sources.paper.is_dir():
            for name in sources.paper_accounts():
                try:
                    status = sources.paper_status(name)
                except ApiError:
                    alerts.append(f"paper_unreadable:{name}")
                    continue
                if status["halted"] or status["breaker"] != "armed":
                    alerts.append(f"paper_needs_attention:{name}")
        return {**snapshot, "alerts": alerts}

    logger.info("api_initialized")
    return app
