"""Orchestrator API (Specification/06-interfaces.md section 2), port 8088, internal ingress only (SEC-09)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ValidationError
from shipyard_common import telemetry
from shipyard_common.config import get_settings
from shipyard_common.contracts import HULL_ID_PATTERN, ErrorResponse, PlannerDecision, RunStartRequest
from shipyard_common.events import to_sse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .runner import ApiError, RunDriver
from .warmup import warmup

log = logging.getLogger("shipyard.orchestrator")

PING_SECONDS = 15.0
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def error_response(status: int, code: str, message: str, details: list[str] | None = None) -> JSONResponse:
    body = ErrorResponse(error=code, message=message, details=details or [], trace_id=telemetry.current_trace_id())
    return JSONResponse(body.dump(), status_code=status)


async def parse_body[M: BaseModel](request: Request, model: type[M]) -> M:
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise ApiError(400, "INVALID_REQUEST", "the request body must be JSON") from exc
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        details = [f"{'.'.join(str(p) for p in e['loc']) or 'body'}: {e['msg']}" for e in exc.errors()]
        raise ApiError(400, "INVALID_REQUEST", f"the request is not a valid {model.__name__}", details) from exc


def _after_seq(request: Request) -> int:
    for value in (request.headers.get("last-event-id"), request.query_params.get("after")):
        if value is not None and value.strip():
            try:
                return int(value.strip())
            except ValueError as exc:
                raise ApiError(400, "INVALID_REQUEST", "Last-Event-ID and after must be integers") from exc
    return -1


async def sse_frames(events: AsyncIterator[Any], ping_seconds: float) -> AsyncIterator[str]:
    """SSE frames for the events, with a ``: ping`` comment whenever no event was sent for ``ping_seconds``."""
    iterator = events.__aiter__()
    pending: asyncio.Future[Any] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(iterator.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=ping_seconds)
            if not done:
                yield ": ping\n\n"
                continue
            finished, pending = pending, None
            try:
                event = finished.result()
            except StopAsyncIteration:
                return
            yield to_sse(event)
    finally:
        if pending is not None:
            pending.cancel()
            with suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            with suppress(RuntimeError):
                await aclose()


async def _startup_warmup(driver: RunDriver) -> None:
    try:
        result = await warmup(driver)
        failed = [f"{c.name} ({c.detail})" for c in result.components if not c.ok]
        if failed:
            log.warning("startup warm-up: not ready: %s", "; ".join(failed))
        else:
            log.info("startup warm-up: all components ready")
    except Exception:  # noqa: BLE001
        log.exception("startup warm-up failed")


def create_app(driver: RunDriver | None = None, *, startup_warmup: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings = get_settings()
        telemetry.configure("orchestrator")
        if getattr(app.state, "driver", None) is None:
            app.state.driver = RunDriver(settings)
        task = asyncio.create_task(_startup_warmup(app.state.driver)) if startup_warmup else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await app.state.driver.close()

    app = FastAPI(title="Smart Shipyard Orchestrator", version="1.0.0", lifespan=lifespan)
    app.state.driver = driver

    def runs(request: Request) -> RunDriver:
        current = request.app.state.driver
        if current is None:
            current = request.app.state.driver = RunDriver(get_settings())
        return current

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "INVALID_REQUEST"}.get(exc.status_code, "INVALID_REQUEST")
        return error_response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _internal(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error (trace %s)", telemetry.current_trace_id(), exc_info=exc)
        return error_response(500, "INTERNAL", "unexpected error")

    @app.post("/runs", status_code=202)
    async def start_run(request: Request) -> JSONResponse:
        body = await parse_body(request, RunStartRequest)
        accepted = await runs(request).start_run(body)
        return JSONResponse(accepted.dump(), status_code=202)

    @app.get("/runs/{run_id}")
    async def get_run(run_id: str, request: Request) -> JSONResponse:
        return JSONResponse((await runs(request).view(run_id)).dump())

    @app.get("/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request) -> StreamingResponse:
        events = await runs(request).events(run_id, _after_seq(request))
        return StreamingResponse(sse_frames(events, PING_SECONDS), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.post("/runs/{run_id}/decision", status_code=202)
    async def decide(run_id: str, request: Request) -> JSONResponse:
        body = await parse_body(request, PlannerDecision)
        accepted = await runs(request).decide(run_id, body)
        return JSONResponse(accepted.dump(), status_code=202)

    @app.get("/yard")
    async def yard(request: Request, hullId: str = "H-2601") -> JSONResponse:  # noqa: N803 - wire name
        if not re.fullmatch(HULL_ID_PATTERN, hullId):
            raise ApiError(404, "NOT_FOUND", f"hull {hullId} was not found")
        return JSONResponse((await runs(request).yard_snapshot(hullId)).dump())

    @app.post("/warmup")
    async def run_warmup(request: Request) -> JSONResponse:
        return JSONResponse((await warmup(runs(request))).dump())

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
