"""Constraint solver API (Specification/06-interfaces.md §8.1, 07-agents.md §7).

``POST /solve`` takes a ``SolverRequest`` and returns a ``SolverResponse`` with one option per requested
strategy, in request order. CP-SAT is CPU bound, so it runs in a worker thread and the event loop stays
responsive (for example for ``/healthz`` probes). Internal ingress only, no authentication (SEC-09).
"""

from __future__ import annotations

import logging
import time
from importlib import metadata

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from shipyard_common import telemetry
from shipyard_common.contracts import ErrorResponse, SolverRequest
from shipyard_common.solver_core import solve
from starlette.exceptions import HTTPException as StarletteHTTPException

SERVICE_NAME = "solver"
log = logging.getLogger("shipyard.solver")


def error_response(status: int, error: str, message: str, details: list[str] | None = None) -> JSONResponse:
    """An ``ErrorResponse`` body (06 §1.3) carrying the current trace ID."""
    body = ErrorResponse(error=error, message=message, details=details or [], trace_id=telemetry.current_trace_id())
    return JSONResponse(status_code=status, content=body.dump())


def validation_details(exc: RequestValidationError) -> list[str]:
    """Field errors as ``<camelCase path>: <message>``; ``$`` stands for the whole body."""
    details: list[str] = []
    for err in exc.errors():
        path = ".".join(str(part) for part in err.get("loc", ()) if part != "body")
        details.append(f"{path or '$'}: {err.get('msg', 'invalid value')}")
    return details


def ortools_version() -> str | None:
    try:
        return metadata.version("ortools")
    except metadata.PackageNotFoundError:
        return None


def create_app() -> FastAPI:
    # Telemetry first, so the Azure Monitor FastAPI instrumentation applies to the app created below.
    telemetry.configure(SERVICE_NAME)
    app = FastAPI(title="Smart Shipyard constraint solver", version="1.0.0")

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(400, "INVALID_REQUEST", "Invalid SolverRequest", validation_details(exc))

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

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        version = ortools_version()
        if version is None:
            return error_response(503, "INTERNAL", "OR-Tools is not installed")
        return JSONResponse({"status": "ok", "ortools": version})

    @app.post("/solve")
    async def solve_endpoint(body: SolverRequest) -> JSONResponse:
        started = time.perf_counter()
        try:
            response = await run_in_threadpool(solve, body)
        except ValidationError:
            # A contract model failed to build inside the solver: a defect, not a bad request.
            log.exception("Solver produced an invalid response for run %s", body.run_id)
            return error_response(500, "INTERNAL", "Unexpected solver error")
        except ValueError as exc:
            # Semantic validation in solver_core, e.g. costs that are not multiples of USD 1,000.
            return error_response(400, "INVALID_REQUEST", str(exc), [str(exc)])
        except Exception:
            log.exception("Solver failed for run %s", body.run_id)
            return error_response(500, "INTERNAL", "Unexpected solver error")
        log.info(
            "Solved run %s hull %s: %d option(s) in %d ms",
            body.run_id,
            body.hull_id,
            len(response.options),
            int((time.perf_counter() - started) * 1000),
        )
        return JSONResponse(response.dump())

    return app


app = create_app()
