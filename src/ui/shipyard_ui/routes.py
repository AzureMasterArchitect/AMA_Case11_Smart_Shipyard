"""BFF routes (Specification/06-interfaces.md section 4.1) and the decision flow (section 4.3)."""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal

import anyio
import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from shipyard_common import telemetry
from shipyard_common.contracts import (
    CHANGE_ORDER_PATTERN,
    HULL_ID_PATTERN,
    RUN_ID_PATTERN,
    CommitRequest,
    CommitResponse,
    ContractModel,
    PermitIssueRequest,
    PlannerDecision,
    RunAccepted,
    RunStartRequest,
)
from starlette.types import Receive, Scope, Send

from .errors import ApiError, upstream_error_summary, validation_details
from .obo import COMMIT_SCOPE, PERMIT_SCOPE
from .security import PlannerUser, SafetyOfficerUser, SignedIn
from .services import Services, services
from .upstream import DECISION_TIMEOUT, SLOW_ORCHESTRATOR_TIMEOUT

log = logging.getLogger("shipyard.ui")

router = APIRouter()

DEFAULT_HULL_ID = "H-2601"
# Titles only: the change-order documents themselves stay in the design enclave (SEC-05).
CHANGE_ORDERS: tuple[tuple[str, str], ...] = (
    ("CO-117", "Dual-fuel (LNG-ready) main engine preparation"),
    ("CO-118", "Exhaust gas scrubber foundation reinforcement"),
    ("CO-119", "Deckhouse cabin layout change"),
)
MAX_BODY_BYTES = 64 * 1024
SEQ_PATTERN = re.compile(r"-?\d{1,9}")
SSE_HEADERS = {"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class StartRunBody(ContractModel):
    change_order_id: str = Field(pattern=CHANGE_ORDER_PATTERN)


class DecisionBody(ContractModel):
    proposal_id: str = Field(min_length=1, max_length=100)
    option_id: str | None = Field(default=None, max_length=20)
    decision: Literal["APPROVE", "REJECT"]
    comment: str = Field(default="", max_length=500)


# -- helpers --------------------------------------------------------------------------------
def new_run_id(now: datetime | None = None) -> str:
    """``run-<yyyymmdd>-<hhmmss>-<4 hex>`` in UTC (06 section 1.2)."""
    now = now or datetime.now(UTC)
    return f"run-{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def check_run_id(run_id: str) -> None:
    if not re.fullmatch(RUN_ID_PATTERN, run_id):
        raise ApiError(400, "INVALID_REQUEST", "Invalid run ID", [f"runId: must match {RUN_ID_PATTERN}"])


def check_sequence(name: str, value: str) -> str:
    value = value.strip()
    if not SEQ_PATTERN.fullmatch(value) or int(value) < -1:
        raise ApiError(400, "INVALID_REQUEST", f"Invalid {name}", [f"{name}: must be an event sequence number >= -1"])
    return str(int(value))


async def read_body[M: BaseModel](request: Request, model: type[M]) -> M:
    """Parses the JSON body after authentication, so 401/403 take precedence over 400."""
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY_BYTES:
            raise ApiError(400, "INVALID_REQUEST", "Request body is too large", [f"Limit: {MAX_BODY_BYTES} bytes"])
    try:
        return model.model_validate_json(bytes(raw) or b"{}")
    except ValidationError as exc:
        raise ApiError(400, "INVALID_REQUEST", "Invalid request body", validation_details(exc)) from exc


def parse_upstream[M: BaseModel](model: type[M], response: httpx.Response, name: str) -> M:
    try:
        return model.model_validate_json(response.content)
    except ValidationError as exc:
        raise ApiError(
            502, "UPSTREAM_ERROR", f"{name} returned an unexpected response", validation_details(exc)[:5]
        ) from exc


def relay(response: httpx.Response) -> Response:
    """Returns a successful downstream JSON response unchanged."""
    return Response(
        content=response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type", "application/json"),
    )


# -- server-sent events -----------------------------------------------------------------------
async def _relay_events(upstream: httpx.Response, run_id: str) -> AsyncIterator[bytes]:
    try:
        async for chunk in upstream.aiter_bytes():
            if chunk:
                yield chunk
    except httpx.HTTPError as exc:
        # No ping for 45 s, connection reset or an ingress timeout: end the stream; the SPA
        # reconnects with Last-Event-ID.
        log.info("Event stream of %s ended: %s", run_id, type(exc).__name__)
    finally:
        with anyio.CancelScope(shield=True):
            await upstream.aclose()


class EventStreamResponse(StreamingResponse):
    """Relays the Orchestrator's event stream chunk by chunk (no buffering).

    The upstream connection is closed when the browser disconnects or the stream ends.
    """

    def __init__(self, upstream: httpx.Response, run_id: str) -> None:
        super().__init__(_relay_events(upstream, run_id), headers=dict(SSE_HEADERS))
        self.upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.upstream.aclose()


# -- decision flow --------------------------------------------------------------------------
async def notify_orchestrator(svc: Services, decision: PlannerDecision) -> None:
    """Step 4 of the decision flow: retries on connection errors, timeouts and 5xx (not on 4xx)."""
    path = f"/runs/{decision.run_id}/decision"
    last_error = ""
    for attempt in range(len(svc.retry_delays) + 1):
        if attempt:
            await svc.sleep(svc.retry_delays[attempt - 1])
        try:
            response = await svc.orchestrator.request("POST", path, json=decision.dump(), http_timeout=DECISION_TIMEOUT)
        except ApiError as exc:
            last_error = "; ".join([exc.message, *exc.details])
            continue
        if response.is_success:
            return
        summary = upstream_error_summary(response)
        last_error = f"Orchestrator returned HTTP {response.status_code}" + (f": {summary}" if summary else "")
        if response.status_code < 500:
            break
    log.error("Decision for %s was committed but the Orchestrator was not notified: %s", decision.run_id, last_error)
    raise ApiError(
        502,
        "UPSTREAM_ERROR",
        "The decision was recorded in the ledger, but the Orchestrator could not be notified. "
        "Submit the same decision again to retry.",
        [f"commitId: {decision.commit_id}", last_error],
    )


# -- routes ---------------------------------------------------------------------------------
@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/api/config")
async def get_config(request: Request) -> dict[str, Any]:
    """Public settings for MSAL.js (no authentication)."""
    settings = services(request).settings
    tenant = settings.tenant_id
    ui_uri = settings.ui_app_id_uri.rstrip("/")
    return {
        "tenantId": tenant,
        "clientId": settings.ui_client_id,
        "authority": f"https://login.microsoftonline.com/{tenant}" if tenant else "",
        "apiScope": f"{ui_uri}/user_impersonation" if ui_uri else "",
        "authMode": settings.auth_mode,
        "hullId": DEFAULT_HULL_ID,
        "changeOrders": [{"id": co_id, "title": title} for co_id, title in CHANGE_ORDERS],
    }


@router.get("/api/me")
async def get_me(caller: SignedIn) -> dict[str, Any]:
    principal = caller.principal
    return {"name": principal.name, "objectId": principal.object_id, "roles": sorted(principal.roles)}


@router.post("/api/runs")
async def start_run(request: Request, caller: PlannerUser) -> JSONResponse:
    body = await read_body(request, StartRunBody)
    svc = services(request)
    run_id = new_run_id()
    start = RunStartRequest(
        change_order_id=body.change_order_id,
        hull_id=DEFAULT_HULL_ID,
        run_id=run_id,
        started_by=caller.principal.name[:256] or None,
    )
    with telemetry.run_context(run_id, "ui.start_run", **{"shipyard.change_order_id": body.change_order_id}):
        response = await svc.orchestrator.call("POST", "/runs", json=start.dump())
    accepted = parse_upstream(RunAccepted, response, svc.orchestrator.name)
    accepted = accepted.model_copy(update={"events_url": f"/api/runs/{accepted.run_id}/events"})
    log.info("Run %s started for %s", accepted.run_id, body.change_order_id)
    return JSONResponse(accepted.dump(), status_code=202)


@router.get("/api/runs/{run_id}")
async def get_run(run_id: str, request: Request, caller: SignedIn) -> Response:
    check_run_id(run_id)
    svc = services(request)
    return relay(await svc.orchestrator.call("GET", f"/runs/{run_id}"))


@router.get("/api/runs/{run_id}/events")
async def get_run_events(run_id: str, request: Request, caller: SignedIn) -> Response:
    check_run_id(run_id)
    headers = {"Accept": "text/event-stream", "Accept-Encoding": "identity", "Cache-Control": "no-cache"}
    params: dict[str, str] = {}
    last_event_id = request.headers.get("last-event-id", "").strip()
    if last_event_id:
        headers["Last-Event-ID"] = check_sequence("Last-Event-ID", last_event_id)
    after = request.query_params.get("after")
    if after is not None and after.strip():
        params["after"] = check_sequence("after", after)
    svc = services(request)
    upstream = await svc.orchestrator.open_stream(
        f"/runs/{run_id}/events", headers=headers, params=params, http_timeout=svc.sse_timeout
    )
    return EventStreamResponse(upstream, run_id)


@router.post("/api/runs/{run_id}/decision")
async def post_decision(run_id: str, request: Request, caller: PlannerUser) -> JSONResponse:
    check_run_id(run_id)
    body = await read_body(request, DecisionBody)
    svc = services(request)
    with telemetry.run_context(run_id, "ui.decision", **{"shipyard.decision": body.decision}):
        token = await svc.obo.token_for(caller, COMMIT_SCOPE)
        commit_request = CommitRequest(
            run_id=run_id,
            proposal_id=body.proposal_id,
            option_id=body.option_id,
            decision=body.decision,
            comment=body.comment,
        )
        response = await svc.commit_api.call("POST", "/api/commit", json=commit_request.dump(), token=token)
        commit = parse_upstream(CommitResponse, response, svc.commit_api.name)
        decision = PlannerDecision(
            run_id=run_id,
            proposal_id=body.proposal_id,
            option_id=body.option_id,
            decision=body.decision,
            comment=body.comment,
            decided_by=caller.principal.name or None,
            commit_id=commit.commit_id,
        )
        await notify_orchestrator(svc, decision)
    log.info("Decision %s for %s committed as %s", body.decision, run_id, commit.commit_id)
    return JSONResponse(commit.dump())


@router.get("/api/runs/{run_id}/ledger")
async def get_ledger(run_id: str, request: Request, caller: PlannerUser) -> Response:
    check_run_id(run_id)
    svc = services(request)
    token = await svc.obo.token_for(caller, COMMIT_SCOPE)
    return relay(await svc.commit_api.call("GET", f"/api/runs/{run_id}/ledger", token=token))


@router.post("/api/reset")
async def reset_demo(request: Request, caller: PlannerUser) -> Response:
    svc = services(request)
    token = await svc.obo.token_for(caller, COMMIT_SCOPE)
    response = await svc.commit_api.call("POST", "/api/reset", token=token)
    log.info("Demo data reset by %s", caller.principal.name)
    return relay(response)


@router.post("/api/permits")
async def issue_permit(request: Request, caller: SafetyOfficerUser) -> Response:
    body = await read_body(request, PermitIssueRequest)
    svc = services(request)
    token = await svc.obo.token_for(caller, PERMIT_SCOPE)
    if body.run_id:
        with telemetry.run_context(body.run_id, "ui.issue_permit"):
            response = await svc.commit_api.call("POST", "/api/ptw/permits", json=body.dump(), token=token)
    else:
        response = await svc.commit_api.call("POST", "/api/ptw/permits", json=body.dump(), token=token)
    return relay(response)


@router.get("/api/yard")
async def get_yard(request: Request, caller: SignedIn) -> Response:
    hull_id = (request.query_params.get("hullId") or DEFAULT_HULL_ID).strip()
    if not re.fullmatch(HULL_ID_PATTERN, hull_id):
        raise ApiError(400, "INVALID_REQUEST", "Invalid hull ID", [f"hullId: must match {HULL_ID_PATTERN}"])
    svc = services(request)
    response = await svc.orchestrator.call(
        "GET", "/yard", params={"hullId": hull_id}, http_timeout=SLOW_ORCHESTRATOR_TIMEOUT
    )
    return relay(response)


@router.post("/api/warmup")
async def warmup(request: Request, caller: PlannerUser) -> Response:
    svc = services(request)
    return relay(await svc.orchestrator.call("POST", "/warmup", http_timeout=SLOW_ORCHESTRATOR_TIMEOUT))
