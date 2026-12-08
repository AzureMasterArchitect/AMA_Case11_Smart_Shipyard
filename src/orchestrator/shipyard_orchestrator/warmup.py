"""``POST /warmup`` (Specification/06-interfaces.md section 3, NFR-04).

Every dependency is checked in parallel with a 10 s timeout. Failures are reported per component; warm-up
never fails with an HTTP error.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import httpx
from shipyard_common.contracts import ComponentHealth, WarmupResponse

from .clients.tokens import bearer_headers
from .runner import RunDriver
from .services import PERSONAS, A2AImpact, A2APartners, InProcessYardTools

CHECK_TIMEOUT = 10.0
EXPECTED_TOOLS = {
    "get_hull_schedule",
    "get_mes_progress",
    "get_work_packages",
    "get_permits",
    "get_welder_roster",
    "check_offer",
}
OFFLINE = "offline mode (skipped)"
IN_PROCESS = "in-process"


async def check(name: str, probe: Callable[[], Awaitable[str]], timeout_s: float = CHECK_TIMEOUT) -> ComponentHealth:
    started = time.perf_counter()
    try:
        detail = await asyncio.wait_for(probe(), timeout_s)
        ok = True
    except TimeoutError:
        ok, detail = False, f"timed out after {timeout_s:g} s"
    except Exception as exc:  # noqa: BLE001 - reported per component
        text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
        ok, detail = False, (f"{type(exc).__name__}: {text}" if text else type(exc).__name__)[:300]
    return ComponentHealth(
        name=name, ok=ok, latency_ms=int((time.perf_counter() - started) * 1000), detail=detail or "ok"
    )


async def warmup(driver: RunDriver) -> WarmupResponse:
    settings = driver.settings
    adapters = driver.adapters

    async def solver() -> str:
        return await adapters.solver.health(CHECK_TIMEOUT)

    async def yard_tools() -> str:
        names = set(await adapters.yard_tools.list_tools(identity="orchestrator"))
        missing = sorted(EXPECTED_TOOLS - names)
        if missing:
            raise RuntimeError(f"missing tools: {', '.join(missing)}")
        return IN_PROCESS if isinstance(adapters.yard_tools, InProcessYardTools) else f"{len(names)} tools"

    async def design_agent() -> str:
        impact = adapters.impact
        if not isinstance(impact, A2AImpact):
            return IN_PROCESS
        headers = await bearer_headers(impact.audience, "orchestrator")
        card = await impact.client.agent_card(headers=headers, timeout_s=CHECK_TIMEOUT)
        return f"{card.get('name', 'agent card')} (token {'acquired' if headers else 'not required'})"

    def partner(persona: str) -> Callable[[], Awaitable[str]]:
        async def probe() -> str:
            partners = adapters.partners
            if not isinstance(partners, A2APartners):
                return IN_PROCESS
            card = await partners.client(persona).agent_card(
                headers=await partners.headers(persona), timeout_s=CHECK_TIMEOUT
            )
            return str(card.get("name", "agent card"))

        return probe

    async def cosmos() -> str:
        await asyncio.to_thread(driver.store.get, "runs", "warmup-probe", "warmup-probe")
        return "local JSON store" if settings.local_data else "runs container reachable"

    async def knowledge() -> str:
        from shipyard_common.knowledge import get_knowledge

        docs = await asyncio.to_thread(get_knowledge("risk", settings).lookup, ["HW-01"])
        if len(docs) != 1:
            raise RuntimeError(f"lookup(['HW-01']) returned {len(docs)} documents")
        return "local JSON" if settings.local_data else "AI Search"

    def model(use: str) -> Callable[[], Awaitable[str]]:
        async def probe() -> str:
            if settings.offline:
                return OFFLINE
            reply = await adapters.narrator.ping(use)
            return f"reply: {reply or '(empty)'}"

        return probe

    async def commit_api() -> str:
        if not settings.commit_api_url:
            return IN_PROCESS
        async with httpx.AsyncClient(timeout=CHECK_TIMEOUT) as http:
            response = await http.get(settings.commit_api_url.rstrip("/") + "/api/health")
            response.raise_for_status()
        return "healthy"

    probes: list[tuple[str, Callable[[], Awaitable[str]]]] = [
        ("solver", solver),
        ("yard-tools", yard_tools),
        ("design-agent", design_agent),
        *((f"partner-{p}", partner(p)) for p in PERSONAS),
        ("cosmos", cosmos),
        ("knowledge", knowledge),
        ("model-small", model("narrative")),
        ("model-reasoning", model("briefing")),
        ("commit-api", commit_api),
    ]
    components = await asyncio.gather(*(check(name, probe) for name, probe in probes))
    return WarmupResponse(ok=all(c.ok for c in components), components=list(components))
