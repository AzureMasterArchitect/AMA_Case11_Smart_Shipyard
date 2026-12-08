"""Adapter selection and per-run services (Specification/07-agents.md sections 2.1 and 9).

Every external dependency sits behind a small adapter. An empty URL selects the in-process adapter
(tests and ``scripts/run_local.py``); in-process adapters still emit the same ``tool.call`` and ``a2a.*``
events, so the event sequence is identical in every mode (VAL-I01).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from shipyard_common.config import Settings
from shipyard_common.contracts import (
    ActivityEvent,
    EvidenceItem,
    ImpactRequest,
    RunRecord,
    ScreeningResult,
    SolverRequest,
    WorkPackageRequest,
)
from shipyard_common.events import EventBus
from shipyard_common.screening import heuristic_screen, merge
from shipyard_common.store import Store

from .clients.a2a import A2ACallError, A2ADataClient, send_with_retries
from .clients.mcp import McpYardTools, ToolResultError
from .clients.solver import HttpSolver
from .clients.tokens import agent_credential, bearer_headers
from .messages import RunFailure
from .narration import Narrator

log = logging.getLogger("shipyard.orchestrator.services")

DESIGN_AGENT_TIMEOUT = 30.0
PARTNER_TIMEOUT = 15.0
KNOWLEDGE_TIMEOUT = 10.0
PERSONAS = ("welding", "painting", "outfitting")
STAGE_TITLES = {
    "change_lands": "Change lands",
    "agents_replan": "Agents replan",
    "ranked_recovery": "Ranked recovery",
    "planner_commits": "Planner commits",
    "done": "Done",
}


def _json_native(value: Any) -> Any:
    """Same shape as a value that crossed a JSON boundary (dates become strings)."""
    return json.loads(json.dumps(value, default=str))


# ---------------------------------------------------------------------------
# Adapter interfaces
# ---------------------------------------------------------------------------
class YardTools(Protocol):
    url: str

    async def call(self, name: str, args: dict[str, Any], *, identity: str) -> dict[str, Any]: ...

    async def list_tools(self, *, identity: str) -> list[str]: ...


class ImpactClient(Protocol):
    url: str

    async def request(self, data: dict[str, Any]) -> dict[str, Any]: ...


class PartnerClient(Protocol):
    def url_for(self, persona: str) -> str: ...

    async def send(self, persona: str, data: dict[str, Any]) -> dict[str, Any]: ...


class SolverClient(Protocol):
    url: str

    async def solve(self, request: SolverRequest) -> dict[str, Any]: ...

    async def health(self, timeout_s: float) -> str: ...


# ---------------------------------------------------------------------------
# In-process adapters
# ---------------------------------------------------------------------------
class InProcessYardTools:
    url = "in-process://yard-tools"

    def __init__(self, store: Store) -> None:
        self.store = store

    async def call(self, name: str, args: dict[str, Any], *, identity: str) -> dict[str, Any]:
        from yard_tools import tools

        try:
            result = await asyncio.to_thread(tools.call_tool, self.store, name, _json_native(args))
        except tools.ToolError as exc:
            raise ToolResultError(exc.code, exc.message) from exc
        if isinstance(result, str):
            result = json.loads(result)
        return _json_native(result)

    async def list_tools(self, *, identity: str) -> list[str]:
        from yard_tools import tools

        return sorted(tools.TOOLS)


class InProcessImpact:
    url = "in-process://design-change-agent"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def request(self, data: dict[str, Any]) -> dict[str, Any]:
        from shipyard_design_agent.impact_service import ImpactError, derive_impact

        try:
            delta = await derive_impact(ImpactRequest.model_validate(data), self.settings, summarize=False)
        except ImpactError as exc:
            raise RunFailure("UPSTREAM_ERROR", f"design-change agent rejected the request: {exc}") from exc
        return _json_native(delta.dump())


class InProcessPartners:
    def url_for(self, persona: str) -> str:
        return f"in-process://partners/{persona}/"

    async def send(self, persona: str, data: dict[str, Any]) -> dict[str, Any]:
        from shipyard_common import partners

        return _json_native(partners.reply(persona, WorkPackageRequest.model_validate(data)).dump())


class InProcessSolver:
    url = "in-process://solver"

    async def solve(self, request: SolverRequest) -> dict[str, Any]:
        from shipyard_common import solver_core

        response = await asyncio.to_thread(solver_core.solve, request)
        return _json_native(response.dump())

    async def health(self, timeout_s: float) -> str:
        from ortools import __version__

        return f"in-process (ortools {__version__})"


# ---------------------------------------------------------------------------
# Remote adapters
# ---------------------------------------------------------------------------
class A2AImpact:
    """Design-change agent in the enclave: Entra token for ``DESIGN_AGENT_AUDIENCE`` (06 section 8.2)."""

    def __init__(self, url: str, audience: str) -> None:
        self.url = url
        self.audience = audience
        self.client = A2ADataClient(url)

    async def request(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            headers = await bearer_headers(self.audience, "orchestrator")
        except Exception as exc:  # noqa: BLE001
            raise RunFailure("UPSTREAM_ERROR", f"token for the design-change agent failed: {exc}") from exc
        try:
            return await send_with_retries(
                self.client, data, headers=headers, timeout_s=DESIGN_AGENT_TIMEOUT, retries=1, delay=1.0
            )
        except A2ACallError as exc:
            code = "UPSTREAM_TIMEOUT" if exc.timeout else "UPSTREAM_ERROR"
            raise RunFailure(code, f"design-change agent: {exc}") from exc


class A2APartners:
    """Partner agents through the APIM gateway (``PARTNER_GATEWAY_URL/<persona>/``) with subscription keys."""

    def __init__(self, gateway_url: str, key_provider: Any = None) -> None:
        self.base = gateway_url.rstrip("/")
        self.keys = key_provider
        self._clients: dict[str, A2ADataClient] = {}

    def url_for(self, persona: str) -> str:
        return f"{self.base}/{persona}/"

    async def headers(self, persona: str) -> dict[str, str]:
        if self.keys is None:
            return {}
        return {"Ocp-Apim-Subscription-Key": await self.keys.get(persona)}

    def client(self, persona: str) -> A2ADataClient:
        if persona not in self._clients:
            self._clients[persona] = A2ADataClient(self.url_for(persona))
        return self._clients[persona]

    async def send(self, persona: str, data: dict[str, Any]) -> dict[str, Any]:
        headers = await self.headers(persona)
        return await send_with_retries(
            self.client(persona), data, headers=headers, timeout_s=PARTNER_TIMEOUT, retries=0, delay=0.0
        )


# ---------------------------------------------------------------------------
# Screening and knowledge (degrade, never fail a run)
# ---------------------------------------------------------------------------
class Screener:
    """Heuristic in every mode; Prompt Shields in addition when online with a Content Safety endpoint."""

    def __init__(self, settings: Settings) -> None:
        self.endpoint = settings.content_safety_endpoint if not settings.offline else ""

    async def screen(self, text: str) -> tuple[ScreeningResult, str | None]:
        """Returns the merged result and a warning when Prompt Shields was unavailable."""
        heuristic = heuristic_screen(text)
        if not self.endpoint or not text.strip():
            return heuristic, None
        from .clients.prompt_shields import shield_document

        try:
            shields = await shield_document(self.endpoint, agent_credential("negotiation"), text)
        except Exception as exc:  # noqa: BLE001
            return heuristic, f"Prompt Shields unavailable ({type(exc).__name__}); heuristic screening applied"
        return merge(shields, heuristic), None


class KnowledgeLookup:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._knowledge: Any = None

    async def lookup(self, ref_ids: list[str]) -> dict[str, str] | None:
        """Clause and rule text keyed by ``refId``; ``None`` when the lookup failed."""
        from shipyard_common.knowledge import get_knowledge

        try:
            if self._knowledge is None:
                self._knowledge = get_knowledge("risk", self.settings)
            return await asyncio.wait_for(asyncio.to_thread(self._knowledge.lookup, ref_ids), KNOWLEDGE_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            log.warning("knowledge lookup failed: %s", type(exc).__name__)
            return None


# ---------------------------------------------------------------------------
# Adapter selection
# ---------------------------------------------------------------------------
@dataclass
class Adapters:
    yard_tools: YardTools
    impact: ImpactClient
    partners: PartnerClient
    solver: SolverClient
    screener: Screener
    knowledge: KnowledgeLookup
    narrator: Narrator

    @property
    def in_process(self) -> dict[str, bool]:
        return {
            "yard-tools": isinstance(self.yard_tools, InProcessYardTools),
            "design-agent": isinstance(self.impact, InProcessImpact),
            "partners": isinstance(self.partners, InProcessPartners),
            "solver": isinstance(self.solver, InProcessSolver),
        }


def build_adapters(settings: Settings, store: Store) -> Adapters:
    """The single place where adapters are chosen from ``Settings`` (07 section 9)."""
    yard_tools: YardTools = (
        McpYardTools(settings.yard_tools_mcp_url, settings.yard_tools_audience)
        if settings.yard_tools_mcp_url
        else InProcessYardTools(store)
    )
    impact: ImpactClient = (
        A2AImpact(settings.design_agent_url, settings.design_agent_audience)
        if settings.design_agent_url
        else InProcessImpact(settings)
    )
    partners: PartnerClient
    if settings.partner_gateway_url:
        keys = None
        if settings.key_vault_uri:
            from .clients.keyvault import PartnerKeyProvider

            keys = PartnerKeyProvider(settings.key_vault_uri, agent_credential("negotiation"))
        partners = A2APartners(settings.partner_gateway_url, keys)
    else:
        partners = InProcessPartners()
    solver: SolverClient = HttpSolver(settings.solver_url) if settings.solver_url else InProcessSolver()
    return Adapters(
        yard_tools=yard_tools,
        impact=impact,
        partners=partners,
        solver=solver,
        screener=Screener(settings),
        knowledge=KnowledgeLookup(settings),
        narrator=Narrator(settings),
    )


# ---------------------------------------------------------------------------
# Per-run services
# ---------------------------------------------------------------------------
def _describe_args(args: dict[str, Any]) -> str:
    simple = [f"{k}={v}" for k, v in args.items() if isinstance(v, str | int | float | bool)]
    return ", ".join(simple)


@dataclass
class RunServices:
    """Everything an executor needs for one run. Not part of checkpoints: a restored workflow gets fresh services."""

    run_id: str
    settings: Settings
    store: Store
    bus: EventBus
    adapters: Adapters
    record_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    trace_id: str | None = None
    stage: str = "change_lands"

    # -- events ---------------------------------------------------------------
    def emit(
        self,
        type: str,
        agent: str,
        title: str,
        detail: str = "",
        *,
        level: str = "info",
        evidence: list[EvidenceItem] | None = None,
        data: dict[str, Any] | None = None,
    ) -> ActivityEvent:
        return self.bus.emit(
            self.run_id,
            type,  # type: ignore[arg-type]
            agent,
            self.stage,  # type: ignore[arg-type]
            title,
            detail,
            level=level,
            evidence=evidence,
            data=data,
            trace_id=self.trace_id,
        )

    def message(
        self,
        agent: str,
        title: str,
        detail: str = "",
        *,
        kind: str | None = None,
        level: str = "info",
        evidence: list[EvidenceItem] | None = None,
        data: dict[str, Any] | None = None,
    ) -> ActivityEvent:
        payload = {**({"kind": kind} if kind else {}), **(data or {})}
        return self.emit("agent.message", agent, title, detail, level=level, evidence=evidence, data=payload or None)

    async def change_stage(self, stage: str) -> None:
        self.stage = stage
        self.emit("stage.changed", "orchestrator", f"Stage: {STAGE_TITLES[stage]}", data={"stage": stage})
        await self.update_run(stage=stage)

    def last_seq(self) -> int:
        history = self.bus.history(self.run_id)
        return history[-1].seq if history else 0

    # -- run record -----------------------------------------------------------
    async def read_run(self) -> RunRecord | None:
        doc = await asyncio.to_thread(self.store.get, "runs", self.run_id, self.run_id)
        return RunRecord.model_validate(doc) if doc else None

    async def update_run(self, *, pending_events: int = 0, **fields: Any) -> RunRecord:
        """Read-modify-write of the run record under the per-run lock; always refreshes ``lastSeq``/``updatedAt``.

        ``pending_events`` counts events that are emitted right after the update (a terminal event), so the
        record's ``lastSeq`` already points at them.
        """
        async with self.record_lock:

            def _update() -> RunRecord:
                doc = self.store.get("runs", self.run_id, self.run_id)
                if doc is None:
                    raise RunFailure("INTERNAL", f"run record {self.run_id} not found")
                record = RunRecord.model_validate(doc)
                last_seq = self.last_seq() + pending_events
                updated = record.model_copy(update={**fields, "last_seq": last_seq, "updated_at": datetime.now(UTC)})
                self.store.upsert("runs", updated.dump())
                return updated

            try:
                return await asyncio.to_thread(_update)
            except RunFailure:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RunFailure("UPSTREAM_ERROR", f"run record update failed: {exc}") from exc

    async def upsert(self, container: str, doc: dict[str, Any]) -> None:
        try:
            await asyncio.to_thread(self.store.upsert, container, doc)
        except Exception as exc:  # noqa: BLE001
            raise RunFailure("UPSTREAM_ERROR", f"write to {container} failed: {exc}") from exc

    # -- yard tools -------------------------------------------------------------
    async def tool(self, agent: str, identity: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Calls a yard tool and emits ``tool.call`` (06 section 6.3)."""
        started = time.perf_counter()
        error: str | None = None
        try:
            return await self.adapters.yard_tools.call(name, args, identity=identity)
        except ToolResultError as exc:
            error = f"{exc.code}: {exc.message}"
            raise RunFailure("UPSTREAM_ERROR", f"yard tool {name} returned {error}") from exc
        except RunFailure as exc:
            error = exc.message
            raise
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            raise RunFailure("UPSTREAM_ERROR", f"yard tool {name} failed: {error}") from exc
        finally:
            latency = int((time.perf_counter() - started) * 1000)
            described = _describe_args(args)
            self.emit(
                "tool.call",
                agent,
                f"MCP {name}({described})" if described else f"MCP {name}",
                error or "",
                level="warning" if error else "info",
                data={"tool": name, "arguments": args, "ok": error is None, "latencyMs": latency, "identity": identity},
            )
