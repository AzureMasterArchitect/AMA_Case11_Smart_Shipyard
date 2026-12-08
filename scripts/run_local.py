"""Local runner of the Smart Shipyard demo (Specification/03-architecture.md section 8).

In-process mode wires every component into one process through in-process adapters that use the same contracts as
the A2A, MCP and HTTP calls in Azure (integration tests and the rehearsal fallback)::

    python scripts/run_local.py --change-order CO-117 --approve OPT-1
    python scripts/run_local.py --change-order CO-117                 # pauses at the planner decision
    python scripts/run_local.py --run-id <run-id> --reject            # resumes the paused run from its checkpoint

Multi-process mode starts every service on localhost with real HTTP, A2A, MCP and SSE; open http://127.0.0.1:8000::

    python scripts/run_local.py --serve
    python scripts/run_local.py --serve --port-offset 100            # 8100, 8181..8188 when 8000 is taken

Reset the local state (yard documents, runs, proposals, events and workflow checkpoints) to the seed; the ledger is
kept, as in the Azure demo reset::

    python scripts/run_local.py --reset

Local switches (06-interfaces.md section 9): ``LLM_MODE=offline`` unless set otherwise, ``DATA_BACKEND=local``,
``AUTH_MODE=dev``, ``LOCAL_STATE_DIR`` (default ``.local/state``) and ``SHIPYARD_DATA_DIR`` (default ``data``).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
HOST = "127.0.0.1"
CHANGE_ORDERS = ("CO-117", "CO-118", "CO-119")
STARTUP_TIMEOUT_SECONDS = 90.0
STOP_TIMEOUT_SECONDS = 10.0

# ``src/shared`` comes first: the function app folders may hold a vendored copy of shipyard_common.
SOURCE_DIRS = ("shared", "orchestrator", "design_change_agent", "partners", "solver", "yard_tools", "commit_api")

# Variables that switch the Orchestrator and the UI from in-process adapters to remote services.
URL_VARIABLES = (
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


def local_environment() -> dict[str, str]:
    return {
        "LLM_MODE": os.environ.get("LLM_MODE") or "offline",
        "DATA_BACKEND": "local",
        "AUTH_MODE": "dev",
        "LOCAL_STATE_DIR": os.environ.get("LOCAL_STATE_DIR") or str(REPO_ROOT / ".local" / "state"),
        "SHIPYARD_DATA_DIR": os.environ.get("SHIPYARD_DATA_DIR") or str(REPO_ROOT / "data"),
    }


def use_in_process_environment() -> None:
    os.environ.update(local_environment())
    for name in URL_VARIABLES:
        os.environ.pop(name, None)
    sys.path[:0] = [str(SRC / name) for name in SOURCE_DIRS]


def new_run_id() -> str:
    """``run-<yyyymmdd>-<hhmmss>-<4 hex>`` in UTC (06-interfaces.md section 1)."""
    return f"run-{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


# -- reset -----------------------------------------------------------------------------------------------------------
def reset_local_state() -> None:
    from shipyard_common.config import get_settings
    from shipyard_common.store import LocalJsonStore

    get_settings.cache_clear()
    settings = get_settings()
    LocalJsonStore(settings.local_state_dir, settings.seed_dir).reset()
    shutil.rmtree(settings.local_state_dir / "checkpoints", ignore_errors=True)
    print(f"Local state reset to the seed: {settings.local_state_dir}")


# -- in-process mode -------------------------------------------------------------------------------------------------
def format_event(event: Any, verbose: bool) -> str:
    marker = {"success": "+", "warning": "!", "error": "x"}.get(event.level, " ")
    line = f"{event.seq:4d} {marker} {event.stage:<16} {event.agent:<20} {event.type:<18} {event.title}"
    if verbose and event.detail:
        line += f"\n{'':49}{event.detail}"
    return line


class EventPrinter:
    """Prints the run's activity events live and, after the run is idle, any event the subscription missed."""

    def __init__(self, driver: Any, run_id: str, verbose: bool, after_seq: int) -> None:
        self.driver = driver
        self.run_id = run_id
        self.verbose = verbose
        self.last_seq = after_seq
        self._task: asyncio.Task[None] | None = None

    def _print(self, event: Any) -> None:
        if event.seq > self.last_seq:
            print(format_event(event, self.verbose), flush=True)
            self.last_seq = event.seq

    async def _follow(self) -> None:
        async for event in await self.driver.events(self.run_id, self.last_seq):
            self._print(event)

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._follow())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        for event in self.driver.bus.history(self.run_id):
            self._print(event)


async def follow_until_idle(driver: Any, run_id: str, verbose: bool, after_seq: int = -1) -> None:
    printer = EventPrinter(driver, run_id, verbose, after_seq)
    printer.start()
    await driver.wait_idle()
    await printer.stop()


async def last_seq(driver: Any, run_id: str) -> int:
    await driver.ensure_history(run_id)
    history = driver.bus.history(run_id)
    return history[-1].seq if history else -1


def print_options(proposal: Any) -> None:
    print(f"\nProposal {proposal.proposal_id}: {proposal.days_at_risk} days at risk")
    print(
        f"  {'option':<7} {'strategy':<20} {'recovered':>9} {'late':>5} {'cost (USD)':>12} {'score (USD)':>13}"
        "  delivery"
    )
    for option in proposal.options:
        print(
            f"  {option.option_id:<7} {option.strategy:<20} {option.days_recovered:>8}d {option.late_days:>4}d "
            f"{option.added_cost_usd:>12,} {option.score_usd:>13,}  {option.projected_delivery_date}"
        )


async def commit_decision(driver: Any, run_id: str, option_id: str | None, comment: str) -> None:
    """Commits through the Commit API and then resumes the workflow, in the order of the UI BFF (06 section 2.3)."""
    from commit_api.service import build_service
    from shipyard_common.auth import dev_principal
    from shipyard_common.contracts import CommitRequest, PlannerDecision

    record = await driver.read_record(run_id)
    decision = "APPROVE" if option_id else "REJECT"
    principal = dev_principal()
    request = CommitRequest(
        run_id=run_id, proposal_id=record.proposal_id, option_id=option_id, decision=decision, comment=comment
    )
    service = build_service(driver.settings)
    response = await asyncio.to_thread(service.commit, request, principal, record.trace_id)
    print(
        f"\nCommit API: {response.commit_id}, schedule version {response.schedule_version}, hull {response.hull_status}"
        + (" (idempotent replay)" if response.idempotent_replay else "")
    )
    await driver.decide(
        run_id,
        PlannerDecision(
            run_id=run_id,
            proposal_id=record.proposal_id,
            option_id=option_id,
            decision=decision,
            comment=comment,
            decided_by=principal.name or None,
            commit_id=response.commit_id,
        ),
    )


async def run_in_process(args: argparse.Namespace) -> int:
    from commit_api.service import CommitError
    from pydantic import ValidationError
    from shipyard_common.config import get_settings
    from shipyard_common.contracts import RunStartRequest
    from shipyard_orchestrator.runner import ApiError, RunDriver

    get_settings.cache_clear()
    settings = get_settings()
    driver = RunDriver(settings)
    try:
        if args.change_order:
            run_id = args.run_id or new_run_id()
            print(f"Run {run_id}: {args.change_order} on H-2601 (LLM mode {settings.llm_mode}, in-process)\n")
            await driver.start_run(RunStartRequest(change_order_id=args.change_order, run_id=run_id, started_by="dev"))
            await follow_until_idle(driver, run_id, args.verbose)
        else:
            run_id = args.run_id
        record = await driver.read_record(run_id)
        if record is None:
            print(f"Run {run_id} was not found in {settings.local_state_dir}", file=sys.stderr)
            return 1
        if record.status == "AWAITING_DECISION":
            proposal = await driver.read_proposal(record)
            if args.change_order and proposal is not None:
                print_options(proposal)
            if not (args.approve or args.reject):
                print(
                    f"\nThe run is checkpointed and waits for the planner. Resume it with:\n"
                    f"  python scripts/run_local.py --run-id {run_id} --approve OPT-1   (or --reject)"
                )
                return 0
            after = await last_seq(driver, run_id)
            await commit_decision(driver, run_id, args.approve, args.comment)
            print()
            await follow_until_idle(driver, run_id, args.verbose, after)
            record = await driver.read_record(run_id)
        elif args.approve or args.reject:
            print(f"Run {run_id} is {record.status}, not awaiting a decision", file=sys.stderr)
            return 1
        print(f"\nRun {run_id}: {record.status}" + (f" ({record.error})" if record.error else ""))
        return 0 if record.status in ("COMPLETED", "AWAITING_DECISION") else 1
    except (ApiError, CommitError) as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    except ValidationError as exc:
        print(f"INVALID_REQUEST: {exc.errors()[0]['loc'][-1]}: {exc.errors()[0]['msg']}", file=sys.stderr)
        return 1
    finally:
        await driver.close()


# -- multi-process mode ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Service:
    name: str
    app: str
    port: int
    source: str
    health: str
    env: dict[str, str] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}"


def local_services(offset: int = 0) -> list[list[Service]]:
    """Services in start order: the dependencies, then the Orchestrator (warm-up at startup), then the UI.

    ``offset`` moves every port (UI 8000, design agent 8081, partners 8082, solver 8083, yard tools 8084, Commit API
    8085, Orchestrator 8088), so a second stack can run next to the first one with its own ``LOCAL_STATE_DIR``.
    """
    base = f"http://{HOST}"

    def port(number: int) -> int:
        return number + offset

    return [
        [
            Service("solver", "shipyard_solver.app:app", port(8083), "solver", "/healthz"),
            Service("yard-tools", "yard_tools.local_server:app", port(8084), "yard_tools", "/api/health"),
            Service("commit-api", "commit_api.local_app:app", port(8085), "commit_api", "/api/health"),
            Service(
                "design-agent",
                "shipyard_design_agent.app:app",
                port(8081),
                "design_change_agent",
                "/healthz",
                {"PUBLIC_BASE_URL": f"{base}:{port(8081)}"},
            ),
            Service(
                "partners",
                "shipyard_partners.app:app",
                port(8082),
                "partners",
                "/healthz",
                {"PUBLIC_BASE_URL": f"{base}:{port(8082)}"},
            ),
        ],
        [
            Service(
                "orchestrator",
                "shipyard_orchestrator.app:app",
                port(8088),
                "orchestrator",
                "/healthz",
                {
                    "DESIGN_AGENT_URL": f"{base}:{port(8081)}/",
                    "PARTNER_GATEWAY_URL": f"{base}:{port(8082)}",
                    "SOLVER_URL": f"{base}:{port(8083)}",
                    "YARD_TOOLS_MCP_URL": f"{base}:{port(8084)}/runtime/webhooks/mcp",
                    "COMMIT_API_URL": f"{base}:{port(8085)}",
                },
            )
        ],
        [
            Service(
                "ui",
                "shipyard_ui.app:app",
                port(8000),
                "ui",
                "/healthz",
                {"ORCHESTRATOR_URL": f"{base}:{port(8088)}", "COMMIT_API_URL": f"{base}:{port(8085)}"},
            )
        ],
    ]


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex((HOST, port)) == 0


def relay_output(name: str, stream: Any) -> None:
    for line in iter(stream.readline, ""):
        print(f"[{name:<12}] {line.rstrip()}", flush=True)


def start_service(service: Service) -> subprocess.Popen[str]:
    env = {k: v for k, v in os.environ.items() if k not in URL_VARIABLES}
    env.update(local_environment())
    env.update(service.env)
    env["PYTHONPATH"] = os.pathsep.join(str(SRC / name) for name in ("shared", service.source))
    env["PYTHONUNBUFFERED"] = "1"
    command = [sys.executable, "-m", "uvicorn", service.app, "--host", HOST, "--port", str(service.port)]
    process = subprocess.Popen(
        [*command, "--no-access-log"],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    threading.Thread(target=relay_output, args=(service.name, process.stdout), daemon=True).start()
    return process


def wait_healthy(service: Service, process: subprocess.Popen[str]) -> bool:
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(service.url + service.health, timeout=2) as response:  # noqa: S310 - localhost
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.3)
    return False


def stop_all(processes: dict[str, subprocess.Popen[str]]) -> None:
    for process in processes.values():
        if process.poll() is None:
            process.terminate()
    deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
    for process in processes.values():
        try:
            process.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()


def serve(port_offset: int = 0) -> int:
    groups = local_services(port_offset)
    busy = [f"{s.name} ({s.port})" for group in groups for s in group if port_in_use(s.port)]
    if busy:
        print(f"Ports already in use: {', '.join(busy)}. Stop the other processes first.", file=sys.stderr)
        return 1
    env = local_environment()
    processes: dict[str, subprocess.Popen[str]] = {}
    try:
        for group in groups:
            started = {service.name: (service, start_service(service)) for service in group}
            processes.update({name: process for name, (_, process) in started.items()})
            for name, (service, process) in started.items():
                if not wait_healthy(service, process):
                    print(f"{name} did not become healthy on {service.url}{service.health}", file=sys.stderr)
                    return 1
        print(
            f"\nSmart Shipyard runs locally (LLM mode {env['LLM_MODE']}, dev auth, state in {env['LOCAL_STATE_DIR']}):",
            flush=True,
        )
        for group in groups:
            for service in group:
                print(f"  {service.name:<13} {service.url}", flush=True)
        ui = groups[-1][-1]
        print(f"Open the control tower at {ui.url} and press Ctrl+C to stop.\n", flush=True)
        while True:
            for name, process in processes.items():
                if process.poll() is not None:
                    print(f"{name} exited with code {process.returncode}; stopping.", file=sys.stderr)
                    return 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping...", flush=True)
        return 0
    finally:
        stop_all(processes)


# -- command line ----------------------------------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    parser.add_argument("--change-order", choices=CHANGE_ORDERS, help="start an in-process run for a change order")
    parser.add_argument("--run-id", help="run ID of a new run, or of a paused run to resume with --approve/--reject")
    decision = parser.add_mutually_exclusive_group()
    decision.add_argument("--approve", metavar="OPTION_ID", help="approve an option (OPT-1, OPT-2 or OPT-3)")
    decision.add_argument("--reject", action="store_true", help="reject the proposal")
    parser.add_argument("--comment", default="", help="planner comment stored with the decision")
    parser.add_argument("--serve", action="store_true", help="start every service on localhost (multi-process mode)")
    parser.add_argument(
        "--port-offset", type=int, default=0, help="--serve: add this number to every port (default 0, UI on 8000)"
    )
    parser.add_argument("--reset", action="store_true", help="reset the local state to the seed first")
    parser.add_argument("--verbose", action="store_true", help="also print the event details")
    args = parser.parse_args(argv)
    if not 0 <= args.port_offset <= 50000:
        parser.error("--port-offset must be between 0 and 50000")
    if args.port_offset and not args.serve:
        parser.error("--port-offset needs --serve")
    if args.serve and (args.change_order or args.run_id or args.approve or args.reject):
        parser.error("--serve cannot be combined with an in-process run")
    if not (args.serve or args.reset or args.change_order or args.run_id):
        parser.error("choose --change-order, --run-id, --serve or --reset")
    if args.run_id and not args.change_order and not (args.approve or args.reject):
        parser.error("--run-id without --change-order needs --approve or --reject")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    use_in_process_environment()
    if args.reset:
        reset_local_state()
    if args.serve:
        return serve(args.port_offset)
    if args.change_order or args.run_id:
        return asyncio.run(run_in_process(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
