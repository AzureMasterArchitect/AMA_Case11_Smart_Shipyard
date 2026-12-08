"""Per-application services shared by the routes (stored in ``app.state.services``)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx
from fastapi import Request
from shipyard_common.config import Settings

from .obo import OboProvider
from .security import Authenticator
from .upstream import SSE_TIMEOUT, Upstream

# Orchestrator notification after a commit: up to 3 retries (06 section 4.3).
DECISION_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0, 2.0)


@dataclass
class Services:
    settings: Settings
    authenticator: Authenticator
    obo: OboProvider
    orchestrator: Upstream
    commit_api: Upstream
    retry_delays: tuple[float, ...] = DECISION_RETRY_DELAYS
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    sse_timeout: httpx.Timeout = field(default_factory=lambda: SSE_TIMEOUT)

    async def aclose(self) -> None:
        await self.orchestrator.aclose()
        await self.commit_api.aclose()


def services(request: Request) -> Services:
    return request.app.state.services
