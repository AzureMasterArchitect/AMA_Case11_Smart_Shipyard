"""Local ASGI app of the Commit API (port 8085) serving the same handlers as ``function_app.py``.

Start from the repository root::

    PYTHONPATH=src/shared:src/commit_api DATA_BACKEND=local AUTH_MODE=dev \
        python -m uvicorn commit_api.local_app:app --host 127.0.0.1 --port 8085
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from shipyard_common import telemetry
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from commit_api.handlers import SERVICE_NAME, CommitApi, HttpResult, error_result


def _response(result: HttpResult) -> JSONResponse:
    return JSONResponse(result.body, status_code=result.status, headers=result.headers or None)


def create_app(api: CommitApi | None = None) -> FastAPI:
    """Builds the ASGI app; the service (store + ledger) is created lazily on the first request."""
    telemetry.configure(SERVICE_NAME)
    handlers = api or CommitApi()
    application = FastAPI(
        title="Shipyard Schedule Commit API (local)",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @application.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "INVALID_REQUEST"
        return _response(error_result(exc.status_code, code, str(exc.detail)))

    @application.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return _response(
            error_result(400, "INVALID_REQUEST", "The request is invalid.", [str(e) for e in exc.errors()])
        )

    @application.post("/api/commit")
    async def commit(request: Request) -> JSONResponse:
        body = await request.body()
        return _response(await run_in_threadpool(handlers.commit, body, dict(request.headers)))

    @application.get("/api/runs/{run_id}/ledger")
    async def ledger(run_id: str, request: Request) -> JSONResponse:
        return _response(await run_in_threadpool(handlers.ledger, run_id, dict(request.headers)))

    @application.post("/api/reset")
    async def reset(request: Request) -> JSONResponse:
        return _response(await run_in_threadpool(handlers.reset, dict(request.headers)))

    @application.post("/api/ptw/permits")
    async def issue_permit(request: Request) -> JSONResponse:
        body = await request.body()
        return _response(await run_in_threadpool(handlers.issue_permit, body, dict(request.headers)))

    @application.get("/api/health")
    async def health() -> dict[str, Any]:
        return handlers.health().body

    return application


app = create_app()
