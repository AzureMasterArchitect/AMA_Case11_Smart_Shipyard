"""Azure Functions app of the Schedule Commit API and PTW simulator (component C11, Specification/06 section 7).

Python v2 programming model. Every HTTP function uses ``auth_level=ANONYMOUS``: the app has no Easy Auth and
validates the delegated user token in code (SEC-03, SEC-04). The handlers in ``commit_api.handlers`` are shared with
the local ASGI app (``commit_api.local_app``).
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path

import azure.functions as func
from commit_api.handlers import SERVICE_NAME, CommitApi, HttpResult
from shipyard_common import telemetry

_HERE = Path(__file__).resolve().parent
# The deployed package carries a vendored copy of shipyard_common and data/seed (reset); settings are read lazily,
# so the default data folder is set before the first get_settings() call.
if (_HERE / "data").is_dir():
    os.environ.setdefault("SHIPYARD_DATA_DIR", str(_HERE / "data"))

telemetry.configure(SERVICE_NAME)

api = CommitApi()
app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


def _headers(req: func.HttpRequest, context: func.Context | None) -> dict[str, str]:
    """Request headers; the host's trace context (when present) is the parent of the spans of this call."""
    headers = {key.lower(): value for key, value in req.headers.items()}
    trace_context = getattr(context, "trace_context", None)
    trace_parent = getattr(trace_context, "trace_parent", None)
    if trace_parent:
        headers["traceparent"] = trace_parent
        trace_state = getattr(trace_context, "trace_state", None)
        if trace_state:
            headers["tracestate"] = trace_state
    return headers


def _response(result: HttpResult) -> func.HttpResponse:
    return func.HttpResponse(
        json.dumps(result.body), status_code=result.status, headers=dict(result.headers), mimetype="application/json"
    )


def _body(req: func.HttpRequest) -> bytes:
    return req.get_body() or b""


def _route_param(req: func.HttpRequest, name: str) -> str:
    params: Mapping[str, str] = req.route_params or {}
    return params.get(name, "")


@app.route(route="commit", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def commit(req: func.HttpRequest, context: func.Context) -> func.HttpResponse:
    """POST /api/commit: the planner's decision (delegated Schedule.Commit + Planner)."""
    return _response(api.commit(_body(req), _headers(req, context)))


@app.route(route="runs/{runId}/ledger", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def ledger(req: func.HttpRequest, context: func.Context) -> func.HttpResponse:
    """GET /api/runs/{runId}/ledger: the ledger rows of a run (delegated Schedule.Commit + Planner)."""
    return _response(api.ledger(_route_param(req, "runId"), _headers(req, context)))


@app.route(route="reset", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def reset(req: func.HttpRequest, context: func.Context) -> func.HttpResponse:
    """POST /api/reset: restores the operational containers from data/seed (delegated Schedule.Commit + Planner)."""
    return _response(api.reset(_headers(req, context)))


@app.route(route="ptw/permits", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def issue_permit(req: func.HttpRequest, context: func.Context) -> func.HttpResponse:
    """POST /api/ptw/permits: PTW simulator permit issue (delegated Permit.Issue + SafetyOfficer)."""
    return _response(api.issue_permit(_body(req), _headers(req, context)))


@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    """GET /api/health: anonymous warm-up and always-ready probe."""
    return _response(api.health())
