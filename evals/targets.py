"""Run targets of the evaluation set and the rehearsal.

* :class:`InProcessTarget` runs every component in this process with the in-process adapters, local data and a fresh
  ``LOCAL_STATE_DIR`` per run (Specification/03-architecture.md section 8; the rehearsal fallback).
* :class:`HttpTarget` drives a running demo through the UI BFF like the SPA does (Specification/06-interfaces.md
  section 2): reset, start, follow the event stream, decide, then read the run and its ledger rows. It works against
  ``scripts/run_local.py --serve`` and against the Azure deployment.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from evals.scenarios import Scenario

REPO_ROOT = Path(__file__).resolve().parents[1]
# ``src/shared`` comes first: the function app folders may hold a vendored copy of shipyard_common.
SOURCE_DIRS = ("shared", "orchestrator", "design_change_agent", "partners", "solver", "yard_tools", "commit_api")
# Variables that switch the Orchestrator from its in-process adapters to remote services (06 section 9).
REMOTE_VARIABLES = (
    "DESIGN_AGENT_URL",
    "DESIGN_AGENT_AUDIENCE",
    "PARTNER_GATEWAY_URL",
    "KEY_VAULT_URI",
    "SOLVER_URL",
    "YARD_TOOLS_MCP_URL",
    "YARD_TOOLS_AUDIENCE",
    "COMMIT_API_URL",
    "ORCHESTRATOR_URL",
    "PUBLIC_BASE_URL",
)
TERMINAL_EVENTS = frozenset({"run.completed", "run.failed"})
STREAM_READ_TIMEOUT_SECONDS = 75.0  # the Orchestrator pings every 15 s
MAX_STREAM_RECONNECTS = 5
DECISION_RETRIES = 2  # the Commit API is idempotent; 502 means "submit the same decision again"
DEFAULT_RUN_TIMEOUT_SECONDS = 300.0


class TargetError(Exception):
    """The target answered with an error or broke the protocol."""


@dataclass
class RunCapture:
    """Everything a run produced, as JSON documents in the wire format (camelCase, ``None`` values omitted)."""

    scenario_id: str
    target: str
    run_id: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    view: dict[str, Any] | None = None
    commit: dict[str, Any] | None = None
    ledger: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    error: str | None = None


class Target(Protocol):
    kind: str

    async def open(self) -> dict[str, Any]:
        """Prepares the target and describes it for the report."""
        ...

    async def run(self, scenario: Scenario) -> RunCapture: ...

    async def close(self) -> None: ...


def new_run_id() -> str:
    return f"run-eval-{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


# -- in-process ------------------------------------------------------------------------------------------------------
def prepare_in_process_environment() -> None:
    """The switches of ``scripts/run_local.py`` in-process mode: offline LLM unless set, local data, dev auth."""
    os.environ["LLM_MODE"] = os.environ.get("LLM_MODE") or "offline"
    os.environ["DATA_BACKEND"] = "local"
    os.environ["AUTH_MODE"] = "dev"
    os.environ["SHIPYARD_DATA_DIR"] = os.environ.get("SHIPYARD_DATA_DIR") or str(REPO_ROOT / "data")
    for name in REMOTE_VARIABLES:
        os.environ.pop(name, None)
    for path in reversed([str(REPO_ROOT / "src" / name) for name in SOURCE_DIRS]):
        if path not in sys.path:
            sys.path.insert(0, path)


@contextlib.contextmanager
def isolated_state(root: Path | None, keep: bool) -> Iterator[Path]:
    """A fresh ``LOCAL_STATE_DIR`` (seeded on first use), so every run starts from the seed data."""
    from shipyard_common.config import get_settings

    if root is not None:
        root.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="eval-state-", dir=root))
    previous = os.environ.get("LOCAL_STATE_DIR")
    os.environ["LOCAL_STATE_DIR"] = str(state)
    get_settings.cache_clear()
    try:
        yield state
    finally:
        if previous is None:
            os.environ.pop("LOCAL_STATE_DIR", None)
        else:
            os.environ["LOCAL_STATE_DIR"] = previous
        get_settings.cache_clear()
        if not keep:
            shutil.rmtree(state, ignore_errors=True)


class InProcessTarget:
    """Runs a scenario in this process; the decision goes through the Commit API first, as in the UI BFF."""

    kind = "in-process"

    def __init__(self, state_root: Path | None = None, keep_state: bool = False) -> None:
        self.state_root = state_root
        self.keep_state = keep_state

    async def open(self) -> dict[str, Any]:
        from shipyard_common.config import get_settings

        get_settings.cache_clear()
        settings = get_settings()
        return {"kind": self.kind, "llmMode": settings.llm_mode, "dataBackend": settings.data_backend}

    async def close(self) -> None:
        return None

    async def run(self, scenario: Scenario) -> RunCapture:
        capture = RunCapture(scenario.id, self.kind, run_id=new_run_id())
        with isolated_state(self.state_root, self.keep_state):
            try:
                await self._run(scenario, capture)
            except Exception as exc:  # noqa: BLE001 - reported as a failed run
                capture.error = _describe(exc)
        return capture

    async def _run(self, scenario: Scenario, capture: RunCapture) -> None:
        from commit_api.service import build_service
        from shipyard_common.auth import dev_principal
        from shipyard_common.config import get_settings
        from shipyard_common.contracts import CommitRequest, PlannerDecision, RunStartRequest
        from shipyard_orchestrator.runner import RunDriver

        settings = get_settings()
        service = build_service(settings)
        driver = RunDriver(settings)
        run_id = str(capture.run_id)
        try:
            started_at = datetime.now(UTC)
            started = time.perf_counter()
            await driver.start_run(
                RunStartRequest(change_order_id=scenario.change_order_id, run_id=run_id, started_by="evals")
            )
            await driver.wait_idle()
            options = next((e for e in driver.bus.history(run_id) if e.type == "options.ready"), None)
            if options is not None:
                capture.timings["injectToOptionsMs"] = round((options.ts - started_at).total_seconds() * 1000, 1)
            record = await driver.read_record(run_id)
            if record is not None and record.status == "AWAITING_DECISION" and scenario.decision is not None:
                principal = dev_principal()
                request = CommitRequest(
                    run_id=run_id,
                    proposal_id=record.proposal_id,
                    option_id=scenario.decision.option_id,
                    decision=scenario.decision.decision,
                    comment=scenario.decision.comment,
                )
                decided = time.perf_counter()
                response = await asyncio.to_thread(service.commit, request, principal, record.trace_id)
                capture.timings["decisionToLedgerMs"] = _elapsed_ms(decided)
                capture.commit = response.dump()
                await driver.decide(
                    run_id,
                    PlannerDecision(
                        run_id=run_id,
                        proposal_id=record.proposal_id,
                        option_id=scenario.decision.option_id,
                        decision=scenario.decision.decision,
                        comment=scenario.decision.comment,
                        decided_by=principal.name or None,
                        commit_id=response.commit_id,
                    ),
                )
                await driver.wait_idle()
                capture.timings["decisionToCompletedMs"] = _elapsed_ms(decided)
            capture.timings["runMs"] = _elapsed_ms(started)
        finally:
            capture.events = [event.dump() for event in driver.bus.history(run_id)]
            with contextlib.suppress(Exception):
                capture.view = (await driver.view(run_id)).dump()
            with contextlib.suppress(Exception):
                capture.ledger = [row.dump() for row in service.ledger_rows(run_id).rows]
            await driver.close()


# -- HTTP through the UI BFF -----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class SseFrame:
    id: str | None
    event: str | None
    data: str


async def sse_frames(lines: AsyncIterator[str]) -> AsyncIterator[SseFrame]:
    """Parses ``text/event-stream`` lines into frames; comments such as ``: ping`` are skipped."""
    frame_id: str | None = None
    frame_event: str | None = None
    data: list[str] = []
    async for line in lines:
        if not line:
            if data:
                yield SseFrame(frame_id, frame_event, "\n".join(data))
            frame_id, frame_event, data = None, None, []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "id":
            frame_id = value
        elif name == "event":
            frame_event = value
        elif name == "data":
            data.append(value)
    if data:
        yield SseFrame(frame_id, frame_event, "\n".join(data))


class BearerAuth:
    """The ``Authorization`` header for the UI BFF.

    ``AUTH_MODE=dev`` (``run_local.py --serve``) needs none. Against Azure, a token for
    ``<UI_APP_ID_URI>/user_impersonation`` is passed in (``--token`` or ``SHIPYARD_ACCESS_TOKEN``) or acquired by
    signing in with the ``shipyard-ui`` public client (Specification/08-infrastructure.md section 5): a browser sign-in
    with a ``http://localhost`` redirect, or the device code flow. The user needs the ``Planner`` app role.
    """

    def __init__(self, token: str | None = None, device_code: bool = False) -> None:
        self.token = token
        self.device_code = device_code
        self.scope = ""
        self._credential: Any = None

    def configure(self, config: dict[str, Any]) -> None:
        """Uses the public MSAL settings of ``GET /api/config``."""
        if self.token or config.get("authMode", "dev") == "dev":
            return
        client_id, tenant_id, scope = config.get("clientId"), config.get("tenantId"), config.get("apiScope")
        if not (client_id and tenant_id and scope):
            raise TargetError("GET /api/config returned no clientId, tenantId and apiScope for the Entra sign-in")
        from azure.identity import DeviceCodeCredential, InteractiveBrowserCredential

        credential_type = DeviceCodeCredential if self.device_code else InteractiveBrowserCredential
        self._credential = credential_type(client_id=client_id, tenant_id=tenant_id)
        self.scope = scope

    async def headers(self) -> dict[str, str]:
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        if self._credential is None:
            return {}
        access = await asyncio.to_thread(self._credential.get_token, self.scope)
        return {"Authorization": f"Bearer {access.token}"}


def _error_text(response: httpx.Response, what: str) -> str:
    try:
        body = response.json()
        message = f"{body.get('error', '')}: {body.get('message', '')}"
    except ValueError:
        message = response.text[:200]
    return f"{what} returned HTTP {response.status_code} {message}".strip()


class HttpTarget:
    """Drives a running demo through the UI BFF, like the SPA (06 section 2)."""

    kind = "http"

    def __init__(
        self,
        base_url: str,
        auth: BearerAuth | None = None,
        *,
        reset: bool = True,
        warmup: bool = False,
        run_timeout: float = DEFAULT_RUN_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay: float = 2.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth = auth or BearerAuth()
        self.reset = reset
        self.warmup = warmup
        self.run_timeout = run_timeout
        self.retry_delay = retry_delay
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("HttpTarget.open() was not called")
        return self._client

    async def open(self) -> dict[str, Any]:
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(30.0, read=STREAM_READ_TIMEOUT_SECONDS),
            transport=self._transport,
        )
        response = await self.client.get("/api/config")
        if not response.is_success:
            raise TargetError(_error_text(response, "GET /api/config"))
        config = response.json()
        self.auth.configure(config)
        info: dict[str, Any] = {"kind": self.kind, "baseUrl": self.base_url, "authMode": config.get("authMode")}
        if self.warmup:
            started = time.perf_counter()
            response = await self.client.post("/api/warmup", headers=await self.auth.headers(), timeout=180.0)
            info["warmup"] = {"status": response.status_code, "ms": _elapsed_ms(started)}
        return info

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def run(self, scenario: Scenario) -> RunCapture:
        capture = RunCapture(scenario.id, self.kind)
        try:
            async with asyncio.timeout(self.run_timeout):
                await self._run(scenario, capture)
        except TimeoutError:
            capture.error = f"TimeoutError: the run did not finish within {self.run_timeout:.0f} s"
        except Exception as exc:  # noqa: BLE001 - reported as a failed run
            capture.error = _describe(exc)
        return capture

    async def _call(
        self, method: str, path: str, headers: dict[str, str], body: Any = None, retries: int = 0
    ) -> dict[str, Any]:
        for attempt in range(retries + 1):
            response = await self.client.request(method, path, headers=headers, json=body)
            if response.is_success:
                return response.json()
            if response.status_code < 500 or attempt == retries:
                break
            await asyncio.sleep(self.retry_delay * (attempt + 1))
        raise TargetError(_error_text(response, f"{method} {path}"))

    async def _run(self, scenario: Scenario, capture: RunCapture) -> None:
        headers = await self.auth.headers()
        if self.reset:
            await self._call("POST", "/api/reset", headers)
        started = time.perf_counter()
        accepted = await self._call("POST", "/api/runs", headers, {"changeOrderId": scenario.change_order_id})
        run_id = capture.run_id = accepted["runId"]
        try:
            last = await self._follow(run_id, capture, started, TERMINAL_EVENTS | {"decision.requested"}, headers)
            if last["type"] == "decision.requested" and scenario.decision is not None:
                body: dict[str, Any] = {
                    "proposalId": last["data"]["proposalId"],
                    "decision": scenario.decision.decision,
                    "comment": scenario.decision.comment,
                }
                if scenario.decision.option_id:
                    body["optionId"] = scenario.decision.option_id
                decided = time.perf_counter()
                capture.commit = await self._call(
                    "POST", f"/api/runs/{run_id}/decision", headers, body, retries=DECISION_RETRIES
                )
                capture.timings["decisionToLedgerMs"] = _elapsed_ms(decided)
                await self._follow(run_id, capture, started, TERMINAL_EVENTS, headers)
                capture.timings["decisionToCompletedMs"] = _elapsed_ms(decided)
            capture.timings["runMs"] = _elapsed_ms(started)
        finally:
            with contextlib.suppress(Exception):
                capture.view = await self._call("GET", f"/api/runs/{run_id}", headers)
            with contextlib.suppress(Exception):
                capture.ledger = (await self._call("GET", f"/api/runs/{run_id}/ledger", headers)).get("rows", [])

    async def _follow(
        self,
        run_id: str,
        capture: RunCapture,
        started: float,
        stops: frozenset[str],
        headers: dict[str, str],
    ) -> dict[str, Any]:
        """Reads the event stream until an event whose type is in ``stops``; resumes with ``Last-Event-ID``."""
        reconnects = 0
        while True:
            last_seq = capture.events[-1]["seq"] if capture.events else -1
            request_headers = {**headers, "Accept": "text/event-stream"}
            if last_seq >= 0:
                request_headers["Last-Event-ID"] = str(last_seq)
            try:
                async with self.client.stream("GET", f"/api/runs/{run_id}/events", headers=request_headers) as response:
                    if not response.is_success:
                        await response.aread()
                        raise TargetError(_error_text(response, "GET events"))
                    async for frame in sse_frames(response.aiter_lines()):
                        event = json.loads(frame.data)
                        if event.get("seq", -1) <= last_seq:
                            continue
                        capture.events.append(event)
                        last_seq = event["seq"]
                        if event["type"] == "options.ready":
                            capture.timings.setdefault("injectToOptionsMs", _elapsed_ms(started))
                        if event["type"] in stops:
                            return event
            except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError):
                if reconnects >= MAX_STREAM_RECONNECTS:
                    raise
            if reconnects >= MAX_STREAM_RECONNECTS:
                raise TargetError(f"the event stream of {run_id} ended {reconnects + 1} times before {sorted(stops)}")
            reconnects += 1
            await asyncio.sleep(min(self.retry_delay * reconnects, 5.0))


# -- command line ----------------------------------------------------------------------------------------------------
def add_target_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("target (default: in-process, offline, local data)")
    group.add_argument(
        "--base-url",
        help="UI URL of a running demo: http://127.0.0.1:8000 (run_local.py --serve) or https://<ui-fqdn> (Azure)",
    )
    group.add_argument(
        "--token",
        default=os.environ.get("SHIPYARD_ACCESS_TOKEN"),
        help="access token for <UI_APP_ID_URI>/user_impersonation (default: $SHIPYARD_ACCESS_TOKEN or sign-in)",
    )
    group.add_argument("--device-code", action="store_true", help="sign in with the device code flow")
    group.add_argument("--no-reset", action="store_true", help="do not reset the demo data before each run")
    group.add_argument("--warmup", action="store_true", help="POST /api/warmup once before the first run")
    group.add_argument("--run-timeout", type=float, default=DEFAULT_RUN_TIMEOUT_SECONDS, help="seconds per run")
    group.add_argument("--keep-state", action="store_true", help="in-process: keep each run's LOCAL_STATE_DIR")


def target_from_args(args: argparse.Namespace, state_root: Path | None = None) -> Target:
    if args.base_url:
        return HttpTarget(
            args.base_url,
            BearerAuth(args.token, args.device_code),
            reset=not args.no_reset,
            warmup=args.warmup,
            run_timeout=args.run_timeout,
        )
    prepare_in_process_environment()
    return InProcessTarget(state_root=state_root, keep_state=args.keep_state)
