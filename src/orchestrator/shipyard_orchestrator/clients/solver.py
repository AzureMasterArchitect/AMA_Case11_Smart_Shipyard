"""HTTP client for the constraint solver (Specification/06-interfaces.md section 8.1).

Timeout 60 s, one retry after 1 s for timeouts, transport errors and HTTP 5xx.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from shipyard_common.contracts import SolverRequest

from ..messages import RunFailure

TIMEOUT_SECONDS = 60.0


class HttpSolver:
    def __init__(self, url: str, timeout: float = TIMEOUT_SECONDS, retries: int = 1, delay: float = 1.0) -> None:
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.delay = delay

    async def solve(self, request: SolverRequest) -> dict[str, Any]:
        failure: RunFailure | None = None
        for attempt in range(self.retries + 1):
            if attempt:
                await asyncio.sleep(self.delay)
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as http:
                    response = await http.post(f"{self.url}/solve", json=request.dump())
            except httpx.TimeoutException:
                failure = RunFailure("UPSTREAM_TIMEOUT", f"solver timed out after {self.timeout:g} s")
                continue
            except httpx.TransportError as exc:
                failure = RunFailure("UPSTREAM_ERROR", f"solver unreachable: {exc}")
                continue
            if response.status_code >= 500:
                failure = RunFailure("UPSTREAM_ERROR", f"solver returned HTTP {response.status_code}")
                continue
            if response.status_code >= 400:
                raise RunFailure("UPSTREAM_ERROR", f"solver rejected the request: HTTP {response.status_code}")
            try:
                return response.json()
            except ValueError as exc:
                raise RunFailure("CONTRACT_VIOLATION", "solver returned invalid JSON") from exc
        assert failure is not None
        raise failure

    async def health(self, timeout_s: float) -> str:
        async with httpx.AsyncClient(timeout=timeout_s) as http:
            response = await http.get(f"{self.url}/healthz")
            response.raise_for_status()
            body = response.json()
        return f"ortools {body.get('ortools', '?')}"
