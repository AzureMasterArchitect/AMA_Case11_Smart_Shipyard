"""Design-Change Impact Agent A2A server (component C07, 06 §8.2, 07 §3), port 8081, enclave environment.

* ``GET /.well-known/agent-card.json``: agent card (public)
* ``POST /``: A2A JSON-RPC ``SendMessage``; with ``AUTH_MODE=entra`` an app-only Entra token with app role
  ``Impact.Read`` from an allowed caller (``ALLOWED_CLIENT_IDS``) is required before any JSON-RPC processing
* ``GET /healthz``: ``{"status": "ok"}`` (public)
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from fastapi import FastAPI
from shipyard_common import telemetry
from shipyard_common.auth import AuthError, TokenValidator, require_app_role, require_client
from shipyard_common.config import Settings, get_settings
from shipyard_common.contracts import ErrorResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import enclave_store, summary
from .a2a_support import ProtocolContextBuilder, ValidatingRequestHandler
from .card import IMPACT_ROLE, agent_card
from .executor import ImpactExecutor, message_validator

SERVICE_NAME = "design-agent"
SHUTDOWN_GRACE_SECONDS = 5.0
log = logging.getLogger("shipyard.design_agent")

Endpoint = Callable[[Request], Awaitable[Response]]


def error_response(
    status: int, error: str, message: str, details: list[str] | None = None, headers: dict[str, str] | None = None
) -> JSONResponse:
    """An ``ErrorResponse`` body (06 §1.3) carrying the current trace ID."""
    body = ErrorResponse(error=error, message=message, details=details or [], trace_id=telemetry.current_trace_id())
    return JSONResponse(status_code=status, content=body.dump(), headers=headers)


class CallerAuthenticator:
    """Entra check of 06 §1.5: app-only token for ``API_AUDIENCE``, app role ``Impact.Read``, allowed caller."""

    def __init__(self, settings: Settings, validator: TokenValidator | None = None) -> None:
        self.settings = settings
        self._validator = validator

    def check_configuration(self) -> None:
        """Raises ``ValueError`` when ``AUTH_MODE=entra`` lacks the tenant, the audience or the allowed callers."""
        if self.settings.dev_auth:
            return
        self.validator()
        if not self.settings.allowed_client_ids:
            raise ValueError("ALLOWED_CLIENT_IDS is required with AUTH_MODE=entra")

    def validator(self) -> TokenValidator:
        if self._validator is None:
            self._validator = TokenValidator(self.settings.tenant_id, self.settings.audiences)
        return self._validator

    async def authenticate(self, request: Request) -> None:
        if self.settings.dev_auth:
            return
        # Blocking: the first call per signing key fetches the tenant JWKS.
        principal = await run_in_threadpool(self.validator().validate, request.headers.get("authorization"))
        require_app_role(principal, IMPACT_ROLE)
        require_client(principal, list(self.settings.allowed_client_ids))


def authenticated(authenticator: CallerAuthenticator, dispatch: Endpoint) -> Endpoint:
    """Runs authentication before any JSON-RPC processing; failures are 401/403 ``ErrorResponse`` bodies."""

    async def endpoint(request: Request) -> Response:
        try:
            await authenticator.authenticate(request)
        except AuthError as exc:
            log.warning("Rejected A2A call (%s): %s", exc.status, exc.message)
            if exc.status == 401:
                return error_response(401, "UNAUTHORIZED", exc.message, headers={"WWW-Authenticate": "Bearer"})
            return error_response(403, "FORBIDDEN", exc.message)
        except ValueError:
            log.error("Authentication is not configured (AZURE_TENANT_ID, API_AUDIENCE)")
            return error_response(500, "INTERNAL", "Authentication is not configured")
        return await dispatch(request)

    return endpoint


def create_app(settings: Settings | None = None, *, validator: TokenValidator | None = None) -> FastAPI:
    """The ASGI app. ``validator`` replaces the tenant JWKS validator (tests sign tokens with a local key)."""
    settings = (settings or get_settings()).validate()
    authenticator = CallerAuthenticator(settings, validator)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        authenticator.check_configuration()
        if not settings.local_data and not settings.enclave_blob_endpoint:
            raise ValueError("ENCLAVE_BLOB_ENDPOINT is required with DATA_BACKEND=azure")
        yield
        try:
            async with asyncio.timeout(settings.llm_timeout_seconds + SHUTDOWN_GRACE_SECONDS):
                await summary.drain_summaries()
        except TimeoutError:
            log.warning("Shutting down before every enclave change summary was written")
        await summary.close_model_clients()
        await enclave_store.aclose()

    # Telemetry first, so the Azure Monitor FastAPI instrumentation applies to the app created below.
    telemetry.configure(SERVICE_NAME)
    app = FastAPI(
        title="Design-Change Impact Agent",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    card = agent_card(settings)
    handler = ValidatingRequestHandler(
        validate_message=message_validator(settings),
        agent_executor=ImpactExecutor(settings),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    app.router.routes.extend(create_agent_card_routes(card))
    rpc_route = create_jsonrpc_routes(handler, rpc_url="/", context_builder=ProtocolContextBuilder())
    app.add_route("/", authenticated(authenticator, rpc_route[0].endpoint), methods=["POST"])

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return error_response(404, "NOT_FOUND", "Unknown route")
        if exc.status_code >= 500:
            return error_response(exc.status_code, "INTERNAL", "Unexpected error")
        return error_response(exc.status_code, "INVALID_REQUEST", str(exc.detail))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.error("Unhandled %s on %s", type(exc).__name__, request.url.path)
        return error_response(500, "INTERNAL", "Unexpected error")

    return app


app = create_app()
