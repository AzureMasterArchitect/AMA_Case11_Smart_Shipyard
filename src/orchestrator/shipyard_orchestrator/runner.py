"""Run driver (Specification/07-agents.md sections 2.4-2.8).

Runs never execute on the request thread: ``start_run`` and ``decide`` validate, update the run record and
start background tasks. A decision is always applied by restoring the checkpoint in a fresh workflow instance,
so every run exercises the restart path (FR-11).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Coroutine
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import ValidationError
from shipyard_common import telemetry
from shipyard_common.config import Settings
from shipyard_common.contracts import (
    ActivityEvent,
    PlannerDecision,
    Proposal,
    RunAccepted,
    RunRecord,
    RunStartRequest,
    RunView,
    YardSnapshot,
)
from shipyard_common.events import TERMINAL_EVENTS, EventBus, event_document
from shipyard_common.store import Store, get_store

from . import WORKFLOW_NAME
from .clients.mcp import ToolResultError
from .clients.tokens import agent_credential, close_credentials
from .messages import DecisionRequest, RunFailure, RunInput
from .services import Adapters, RunServices, build_adapters
from .workflow import allowed_checkpoint_types, build_workflow

log = logging.getLogger("shipyard.orchestrator.runner")

AGENT = "orchestrator"
MAX_ERROR_LENGTH = 500


class ApiError(Exception):
    """An HTTP error with an ``ErrorResponse`` body (Specification/06-interfaces.md section 1.3)."""

    def __init__(self, status: int, code: str, message: str, details: list[str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or []


class RecordingCheckpointStorage:
    """Delegates to the real storage and remembers the ID of the last saved checkpoint (one wrapper per run)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.last_checkpoint_id: str | None = None

    async def save(self, checkpoint: Any) -> str:
        try:
            checkpoint_id = await self.inner.save(checkpoint)
        except Exception:
            self.last_checkpoint_id = None
            raise
        self.last_checkpoint_id = checkpoint_id
        return checkpoint_id

    async def load(self, checkpoint_id: str) -> Any:
        return await self.inner.load(checkpoint_id)

    async def list_checkpoints(self, *, workflow_name: str) -> list[Any]:
        return await self.inner.list_checkpoints(workflow_name=workflow_name)

    async def list_checkpoint_ids(self, *, workflow_name: str) -> list[str]:
        return await self.inner.list_checkpoint_ids(workflow_name=workflow_name)

    async def get_latest(self, *, workflow_name: str) -> Any:
        return await self.inner.get_latest(workflow_name=workflow_name)

    async def delete(self, checkpoint_id: str) -> bool:
        return await self.inner.delete(checkpoint_id)


class EventWriter:
    """Persists events in order on one background task; a failed write is retried once and then logged."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._queue: asyncio.Queue[dict[str, Any]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def enqueue(self, event: ActivityEvent) -> None:
        doc = event_document(event)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._write(doc)
            return
        if self._queue is None or self._loop is not loop or self._task is None or self._task.done():
            self._loop = loop
            self._queue = asyncio.Queue()
            self._task = loop.create_task(self._run(self._queue), name="shipyard-event-writer")
        self._queue.put_nowait(doc)

    def _write(self, doc: dict[str, Any]) -> None:
        for attempt in range(2):
            try:
                self.store.upsert("runs", doc)
                return
            except Exception as exc:  # noqa: BLE001 - never fails the run (07 section 2.7)
                if attempt:
                    log.warning("event %s was not persisted: %s", doc.get("id"), type(exc).__name__)

    async def _run(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        while True:
            doc = await queue.get()
            try:
                await asyncio.to_thread(self._write, doc)
            finally:
                queue.task_done()

    async def flush(self) -> None:
        if self._queue is not None and self._loop is asyncio.get_running_loop():
            await self._queue.join()

    async def close(self) -> None:
        with suppress(RuntimeError):
            await self.flush()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError, RuntimeError):
                await self._task
            self._task = None


def _first_leaf(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def failure_code(exc: BaseException) -> tuple[str, str]:
    """Maps an exception from the workflow to a ``run.failed`` code (07 section 2.8)."""
    exc = _first_leaf(exc)
    if isinstance(exc, RunFailure):
        return exc.code, exc.message
    if isinstance(exc, TimeoutError | httpx.TimeoutException):
        return "UPSTREAM_TIMEOUT", f"a downstream call timed out ({type(exc).__name__})"
    if isinstance(exc, httpx.HTTPError):
        return "UPSTREAM_ERROR", f"a downstream call failed ({type(exc).__name__}: {exc})"
    if isinstance(exc, ValidationError):
        return "CONTRACT_VIOLATION", f"{exc.title} failed validation ({exc.error_count()} errors)"
    return "INTERNAL", f"unexpected {type(exc).__name__}"


def _event_from_document(doc: dict[str, Any]) -> ActivityEvent:
    return ActivityEvent.model_validate(
        {k: v for k, v in doc.items() if k not in ("id", "docType") and not k.startswith("_")}
    )


class RunDriver:
    """Run registry, per-run locks, checkpoint storage and the background run tasks."""

    def __init__(
        self,
        settings: Settings,
        store: Store | None = None,
        adapters: Adapters | None = None,
        checkpoint_storage: Any = None,
    ) -> None:
        self.settings = settings
        self.store = store or get_store("orchestrator", settings)
        self.writer = EventWriter(self.store)
        self.bus = EventBus(persist=self.writer.enqueue)
        self.adapters = adapters or build_adapters(settings, self.store)
        self._storage = checkpoint_storage
        self._cosmos_client: Any = None
        self._run_locks: dict[str, asyncio.Lock] = {}
        self._record_locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    # -- infrastructure -------------------------------------------------------------
    def checkpoint_storage(self) -> Any:
        if self._storage is None:
            allowed = list(allowed_checkpoint_types())
            if self.settings.local_data:
                from agent_framework import FileCheckpointStorage

                path = self.settings.local_state_dir / "checkpoints"
                path.mkdir(parents=True, exist_ok=True)
                self._storage = FileCheckpointStorage(path, allowed_checkpoint_types=allowed)
            else:
                from agent_framework_azure_cosmos import CosmosCheckpointStorage
                from azure.cosmos.aio import CosmosClient

                self._cosmos_client = CosmosClient(
                    self.settings.cosmos_endpoint, credential=agent_credential("orchestrator")
                )
                container = self._cosmos_client.get_database_client(self.settings.cosmos_database).get_container_client(
                    "checkpoints"
                )
                self._storage = CosmosCheckpointStorage(container_client=container, allowed_checkpoint_types=allowed)
        return self._storage

    @staticmethod
    def _lock(table: dict[str, asyncio.Lock], run_id: str) -> asyncio.Lock:
        lock = table.get(run_id)
        if lock is None:
            lock = table[run_id] = asyncio.Lock()
        return lock

    def services(self, record: RunRecord) -> RunServices:
        return RunServices(
            run_id=record.run_id,
            settings=self.settings,
            store=self.store,
            bus=self.bus,
            adapters=self.adapters,
            record_lock=self._lock(self._record_locks, record.run_id),
            trace_id=record.trace_id,
            stage=record.stage,
        )

    def _spawn(self, coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def wait_idle(self) -> None:
        """Waits for every background run task and for the event writer (tests and ``run_local.py``)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        await self.writer.flush()

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)
        await self.writer.close()
        await self.adapters.narrator.close()
        if self._cosmos_client is not None:
            with suppress(Exception):
                await self._cosmos_client.close()
            self._cosmos_client = None
        await close_credentials()

    # -- reads ------------------------------------------------------------------------
    async def read_record(self, run_id: str) -> RunRecord | None:
        try:
            doc = await asyncio.to_thread(self.store.get, "runs", run_id, run_id)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(502, "UPSTREAM_ERROR", f"run store unavailable ({type(exc).__name__})") from exc
        return RunRecord.model_validate(doc) if doc and doc.get("docType", "run") == "run" else None

    async def read_proposal(self, record: RunRecord) -> Proposal | None:
        if not record.proposal_id:
            return None
        doc = await asyncio.to_thread(self.store.get, "proposals", record.proposal_id, record.run_id)
        return Proposal.model_validate({k: v for k, v in doc.items() if not k.startswith("_")}) if doc else None

    async def view(self, run_id: str) -> RunView:
        record = await self.read_record(run_id)
        if record is None:
            raise ApiError(404, "NOT_FOUND", f"run {run_id} was not found")
        return RunView(run=record, proposal=await self.read_proposal(record))

    async def ensure_history(self, run_id: str) -> None:
        """Loads the persisted events of a run after a process restart, so ``seq`` continues without gaps."""
        if self.bus.history(run_id):
            return
        docs = await asyncio.to_thread(self.store.list, "runs", {"runId": run_id, "docType": "event"})
        events = [_event_from_document(d) for d in docs]
        await self.writer.flush()
        self.bus.load_history(run_id, events)

    async def events(self, run_id: str, after_seq: int = -1) -> AsyncIterator[ActivityEvent]:
        """History with ``seq > after_seq`` and then live events until the run ends (06 section 2.2)."""
        if await self.read_record(run_id) is None:
            raise ApiError(404, "NOT_FOUND", f"run {run_id} was not found")
        await self.ensure_history(run_id)
        return self.bus.subscribe(run_id, after_seq)

    async def yard_snapshot(self, hull_id: str) -> YardSnapshot:
        """``GET /yard``: built from MCP tools with the Orchestrator identity (no Cosmos DB yard roles, ADR-09)."""
        tools = self.adapters.yard_tools
        try:
            schedule = await tools.call("get_hull_schedule", {"hullId": hull_id}, identity="orchestrator")
            permits = await tools.call("get_permits", {}, identity="orchestrator")
        except ToolResultError as exc:
            if exc.code == "NOT_FOUND":
                raise ApiError(404, "NOT_FOUND", exc.message) from exc
            raise ApiError(502, "UPSTREAM_ERROR", f"{exc.code}: {exc.message}") from exc
        except RunFailure as exc:
            raise ApiError(504 if exc.code == "UPSTREAM_TIMEOUT" else 502, exc.code, exc.message) from exc
        except Exception as exc:  # noqa: BLE001
            raise ApiError(502, "UPSTREAM_ERROR", f"yard tools failed ({type(exc).__name__})") from exc
        return YardSnapshot.model_validate(
            {
                "hullId": hull_id,
                "hull": schedule["hull"],
                "activities": schedule.get("activities", []),
                "docks": schedule.get("docks", []),
                "permits": permits.get("permits", []),
                "scheduleVersion": schedule.get("scheduleVersion", schedule["hull"].get("currentScheduleVersion", 1)),
            }
        )

    # -- start ------------------------------------------------------------------------
    async def start_run(self, request: RunStartRequest) -> RunAccepted:
        async with self._lock(self._run_locks, request.run_id):
            if self.bus.history(request.run_id) or await self.read_record(request.run_id) is not None:
                raise ApiError(409, "RUN_EXISTS", f"run {request.run_id} already exists")
            now = datetime.now(UTC)
            record = RunRecord(
                id=request.run_id,
                run_id=request.run_id,
                change_order_id=request.change_order_id,
                hull_id=request.hull_id,
                status="RUNNING",
                stage="change_lands",
                started_by=request.started_by,
                created_at=now,
                updated_at=now,
                workflow_name=WORKFLOW_NAME,
                trace_id=telemetry.current_trace_id(),
            )
            try:
                await asyncio.to_thread(self.store.upsert, "runs", record.dump())
            except Exception as exc:  # noqa: BLE001
                raise ApiError(502, "UPSTREAM_ERROR", f"run store unavailable ({type(exc).__name__})") from exc
        self._spawn(self._start(record, request), name=f"run-{request.run_id}")
        return RunAccepted(run_id=request.run_id, status="RUNNING", events_url=f"/runs/{request.run_id}/events")

    async def _start(self, record: RunRecord, request: RunStartRequest) -> None:
        services = self.services(record)
        try:
            with telemetry.run_context(record.run_id, "run", **{"shipyard.change_order_id": record.change_order_id}):
                trace_id = record.trace_id or telemetry.current_trace_id()
                services.trace_id = trace_id
                services.emit(
                    "run.started",
                    AGENT,
                    f"Run started: {request.change_order_id} on {request.hull_id}",
                    f"Workflow {WORKFLOW_NAME}; LLM mode {self.settings.llm_mode}; data backend "
                    f"{self.settings.data_backend}.",
                    data={
                        "changeOrderId": request.change_order_id,
                        "hullId": request.hull_id,
                        "startedBy": request.started_by,
                        "llmMode": self.settings.llm_mode,
                        "dataBackend": self.settings.data_backend,
                    },
                )
                if trace_id and trace_id != record.trace_id:
                    await services.update_run(trace_id=trace_id)
                storage = RecordingCheckpointStorage(self.checkpoint_storage())
                workflow = build_workflow(services, storage)
                run_input = RunInput(
                    run_id=record.run_id,
                    change_order_id=request.change_order_id,
                    hull_id=request.hull_id,
                    started_by=request.started_by,
                )
                await self._drive(services, storage, workflow.run(run_input, stream=True))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure becomes run.failed
            await self._fail(services, exc)

    async def _drive(self, services: RunServices, storage: RecordingCheckpointStorage, stream: Any) -> None:
        pending: tuple[str, Any] | None = None
        outputs: list[Any] = []
        async for event in stream:
            kind = getattr(event, "type", None)
            if kind == "request_info":
                pending = (event.request_id, event.data)
            elif kind == "output":
                outputs.append(event.data)
        if pending is not None:
            await self._pause(services, storage, *pending)
        elif not outputs:
            raise RunFailure("INTERNAL", "the workflow ended without an output or a pending decision")

    async def _pause(
        self, services: RunServices, storage: RecordingCheckpointStorage, request_id: str, request: Any
    ) -> None:
        checkpoint_id = storage.last_checkpoint_id
        if checkpoint_id is None:
            raise RunFailure("CHECKPOINT_FAILED", "no checkpoint was recorded when the workflow paused")
        try:
            checkpoint = await storage.load(checkpoint_id)
        except Exception as exc:  # noqa: BLE001
            raise RunFailure("CHECKPOINT_FAILED", f"checkpoint {checkpoint_id} cannot be read") from exc
        if request_id not in (getattr(checkpoint, "pending_request_info_events", None) or {}):
            raise RunFailure("CHECKPOINT_FAILED", f"checkpoint {checkpoint_id} has no pending request {request_id}")
        if not isinstance(request, DecisionRequest):
            raise RunFailure("INTERNAL", f"unexpected pending request {type(request).__name__}")
        await services.update_run(
            pending_events=1,
            status="AWAITING_DECISION",
            checkpoint_id=checkpoint_id,
            pending_request_id=request_id,
            proposal_id=request.proposal_id,
            stage="planner_commits",
        )
        services.emit(
            "decision.requested",
            AGENT,
            f"Planner decision requested: {', '.join(request.option_ids)} or reject",
            "The workflow is checkpointed and paused until the planner commits a decision through the Commit API.",
            data={"proposalId": request.proposal_id, "requestId": request_id, "optionIds": list(request.option_ids)},
        )

    async def _fail(self, services: RunServices, exc: BaseException) -> None:
        code, message = failure_code(exc)
        message = message[:MAX_ERROR_LENGTH]
        if code == "INTERNAL":
            log.error("run %s failed (trace %s)", services.run_id, services.trace_id, exc_info=exc)
        else:
            log.warning("run %s failed: %s: %s", services.run_id, code, message)
        history = self.bus.history(services.run_id)
        if history and history[-1].type in TERMINAL_EVENTS:
            return
        try:
            await services.update_run(pending_events=1, status="FAILED", error=f"{code}: {message}")
        except Exception:  # noqa: BLE001
            log.exception("run %s: the FAILED status could not be written", services.run_id)
        services.emit(
            "run.failed",
            AGENT,
            f"Run failed: {code}",
            message,
            level="error",
            data={"code": code, "message": message, "failedStage": services.stage},
        )

    # -- decision -------------------------------------------------------------------
    async def decide(self, run_id: str, decision: PlannerDecision) -> RunAccepted:
        if decision.run_id != run_id:
            raise ApiError(400, "INVALID_REQUEST", "runId in the body does not match the path")
        accepted = RunAccepted(run_id=run_id, status="RUNNING", events_url=f"/runs/{run_id}/events")
        async with self._lock(self._run_locks, run_id):
            record = await self.read_record(run_id)
            if record is None:
                raise ApiError(404, "NOT_FOUND", f"run {run_id} was not found")
            option_id = decision.option_id if decision.decision == "APPROVE" else None
            if record.status == "AWAITING_DECISION":
                if decision.proposal_id != record.proposal_id:
                    raise ApiError(400, "INVALID_REQUEST", f"proposal {decision.proposal_id} is not the run's proposal")
                if decision.decision == "APPROVE":
                    proposal = await self.read_proposal(record)
                    options = {o.option_id for o in proposal.options} if proposal else set()
                    if option_id not in options:
                        raise ApiError(
                            400, "UNKNOWN_OPTION", f"{option_id or 'no option'} is not an option of the proposal"
                        )
                decision = decision.model_copy(update={"option_id": option_id})
                await self.ensure_history(run_id)
                services = self.services(record)
                await services.update_run(
                    pending_events=1,
                    status="RUNNING",
                    decision=decision.decision,
                    option_id=option_id,
                    commit_id=decision.commit_id,
                )
                approved = decision.decision == "APPROVE"
                services.emit(
                    "decision.received",
                    AGENT,
                    f"Planner approved {option_id}" if approved else "Planner rejected the proposal",
                    f"Decided by {decision.decided_by or 'the planner'}; commit {decision.commit_id}."
                    + (f" Comment: {decision.comment}" if decision.comment else ""),
                    data={
                        "decision": decision.decision,
                        "optionId": option_id,
                        "decidedBy": decision.decided_by,
                        "commitId": decision.commit_id,
                    },
                )
                self._spawn(self._resume(record, decision, services), name=f"resume-{run_id}")
                return accepted
            same = record.decision == decision.decision and (record.option_id or None) == option_id
            if record.status in ("RUNNING", "COMPLETED") and record.decision is not None and same:
                return accepted.model_copy(update={"status": record.status})
            raise ApiError(
                409, "RUN_NOT_AWAITING_DECISION", f"run {run_id} is {record.status}, not awaiting a decision"
            )

    async def _resume(self, record: RunRecord, decision: PlannerDecision, services: RunServices) -> None:
        try:
            with telemetry.run_context(record.run_id, "resume", **{"shipyard.decision": decision.decision}):
                if not record.checkpoint_id or not record.pending_request_id:
                    raise RunFailure("CHECKPOINT_FAILED", "the run record has no checkpoint to resume from")
                storage = RecordingCheckpointStorage(self.checkpoint_storage())
                workflow = build_workflow(services, storage)
                stream = workflow.run(
                    checkpoint_id=record.checkpoint_id,
                    responses={record.pending_request_id: decision},
                    stream=True,
                )
                await self._drive(services, storage, stream)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure becomes run.failed
            await self._fail(services, exc)
