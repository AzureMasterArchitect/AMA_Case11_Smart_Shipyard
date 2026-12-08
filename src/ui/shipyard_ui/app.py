"""ASGI application of the control-tower UI: ``uvicorn shipyard_ui.app:app`` (port 8000)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from shipyard_common import telemetry
from shipyard_common.auth import TokenValidator
from shipyard_common.config import Settings, get_settings
from starlette.exceptions import HTTPException as StarletteHTTPException

from .errors import (
    ApiError,
    PassthroughError,
    api_error_response,
    code_for_status,
    error_response,
    passthrough_response,
    validation_details,
)
from .middleware import SecurityHeadersMiddleware
from .obo import MsalOboProvider, NoTokenProvider, OboProvider
from .routes import router
from .security import Authenticator
from .services import DECISION_RETRY_DELAYS, Services
from .upstream import COMMIT_API_TIMEOUT, ORCHESTRATOR_TIMEOUT, Upstream

log = logging.getLogger("shipyard.ui")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> Response:
        return api_error_response(exc)

    @app.exception_handler(PassthroughError)
    async def _passthrough(request: Request, exc: PassthroughError) -> Response:
        return passthrough_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> Response:
        return error_response(400, "INVALID_REQUEST", "Invalid request", validation_details(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> Response:
        message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return error_response(exc.status_code, code_for_status(exc.status_code), message, headers=exc.headers)

    @app.exception_handler(Exception)
    async def _internal(request: Request, exc: Exception) -> Response:
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return error_response(500, "INTERNAL", "Unexpected error")


def create_app(
    settings: Settings | None = None,
    *,
    orchestrator_transport: httpx.AsyncBaseTransport | None = None,
    commit_transport: httpx.AsyncBaseTransport | None = None,
    obo: OboProvider | None = None,
    token_validator: TokenValidator | None = None,
    retry_delays: Iterable[float] = DECISION_RETRY_DELAYS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    static_dir: Path | None = None,
) -> FastAPI:
    """Builds the BFF. Tests inject transports, the OBO provider and a token validator."""
    settings = settings or get_settings()
    # Before FastAPI() so that the Azure Monitor distro instruments the app and httpx clients.
    telemetry.configure("ui")
    svc = Services(
        settings=settings,
        authenticator=Authenticator(settings, token_validator),
        obo=obo or (NoTokenProvider() if settings.dev_auth else MsalOboProvider(settings)),
        orchestrator=Upstream(
            "Orchestrator",
            settings.orchestrator_url,
            "ORCHESTRATOR_URL",
            timeout=ORCHESTRATOR_TIMEOUT,
            transport=orchestrator_transport,
        ),
        commit_api=Upstream(
            "Commit API",
            settings.commit_api_url,
            "COMMIT_API_URL",
            timeout=COMMIT_API_TIMEOUT,
            transport=commit_transport,
        ),
        retry_delays=tuple(retry_delays),
        sleep=sleep,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        log.info(
            "UI BFF starting (auth=%s, orchestrator=%s, commit API=%s)",
            settings.auth_mode,
            settings.orchestrator_url or "-",
            settings.commit_api_url or "-",
        )
        try:
            yield
        finally:
            await svc.aclose()

    app = FastAPI(
        title="Smart Shipyard control tower",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.services = svc
    app.include_router(router)
    _install_exception_handlers(app)
    app.mount("/", StaticFiles(directory=static_dir or STATIC_DIR, html=True, check_dir=False), name="spa")
    app.add_middleware(SecurityHeadersMiddleware)
    return app


app = create_app()
