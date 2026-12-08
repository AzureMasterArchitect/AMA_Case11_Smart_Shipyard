"""Mock partner A2A server (component C08, 06 §8.3, ADR-14).

One app serves three personas, each with its own agent card and JSON-RPC endpoint:

* ``GET /<persona>/.well-known/agent-card.json`` (url ``<PUBLIC_BASE_URL>/<persona>/``)
* ``POST /<persona>/`` (A2A JSON-RPC ``SendMessage``), guarded by the partner allowlist (SEC-06)
* ``GET /healthz``

In Azure, Container Apps authentication (Easy Auth) in front of the app only admits the API Management
identity, so the app itself does not validate tokens.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from fastapi import FastAPI
from shipyard_common import allowlist, partners, telemetry
from shipyard_common.config import Settings, get_settings
from shipyard_common.contracts import ErrorResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .a2a_support import ProtocolContextBuilder, ValidatingRequestHandler
from .personas import PartnerExecutor, persona_card, work_package_request

SERVICE_NAME = "partners"
DEFAULT_PORT = 8082
log = logging.getLogger("shipyard.partners")

Endpoint = Callable[[Request], Awaitable[Response]]


def error_response(status: int, error: str, message: str, details: list[str] | None = None) -> JSONResponse:
    """An ``ErrorResponse`` body (06 §1.3) carrying the current trace ID."""
    body = ErrorResponse(error=error, message=message, details=details or [], trace_id=telemetry.current_trace_id())
    return JSONResponse(status_code=status, content=body.dump())


def public_base_url(settings: Settings) -> str:
    return settings.public_base_url.rstrip("/") or f"http://127.0.0.1:{DEFAULT_PORT}"


async def allowlist_violations(request: Request) -> list[str]:
    """``allowlist.violations`` of the raw request body; an unparsable body counts as a violation."""
    limit = int(allowlist.allowlist()["maxBodyBytes"])
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return allowlist.violations(None, int(declared))
    raw = await request.body()
    body: Any = None
    if len(raw) <= limit:
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
    return allowlist.violations(body, len(raw))


def allowlisted(partner_key: str, dispatch: Endpoint) -> Endpoint:
    """Runs the allowlist pre-check before any JSON-RPC processing (defence in depth behind APIM)."""

    async def endpoint(request: Request) -> Response:
        found = await allowlist_violations(request)
        if found:
            log.warning("Allowlist violation for partner-%s: %s", partner_key, ", ".join(found))
            return error_response(400, "ALLOWLIST_VIOLATION", found[0], found)
        # Starlette caches the body on the request, so the dispatcher re-reads the same bytes.
        return await dispatch(request)

    return endpoint


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    # Telemetry first, so the Azure Monitor FastAPI instrumentation applies to the app created below.
    telemetry.configure(SERVICE_NAME)
    app = FastAPI(
        title="Smart Shipyard mock partners", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None
    )
    base_url = public_base_url(settings)

    for partner_key in partners.PERSONAS:
        card = persona_card(partner_key, base_url)
        handler = ValidatingRequestHandler(
            validate_message=work_package_request,
            agent_executor=PartnerExecutor(partner_key),
            task_store=InMemoryTaskStore(),
            agent_card=card,
        )
        app.router.routes.extend(create_agent_card_routes(card, card_url=f"/{partner_key}/.well-known/agent-card.json"))
        rpc_route = create_jsonrpc_routes(handler, rpc_url=f"/{partner_key}/", context_builder=ProtocolContextBuilder())
        endpoint = allowlisted(partner_key, rpc_route[0].endpoint)
        app.add_route(f"/{partner_key}/", endpoint, methods=["POST"])
        app.add_route(f"/{partner_key}", endpoint, methods=["POST"], include_in_schema=False)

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
        log.exception("Unhandled error on %s", request.url.path)
        return error_response(500, "INTERNAL", "Unexpected error")

    return app


app = create_app()
