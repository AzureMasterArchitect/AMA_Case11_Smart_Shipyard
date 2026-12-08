"""MCP client for the yard tools (Specification/06-interfaces.md section 5).

Streamable HTTP, one stateless session per call. Timeout 15 s; transport errors and timeouts are retried twice
(after 0.5 s and 1 s). Tool results with ``isError: true`` are not retried (Specification/07-agents.md section 2.8).
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

from ..messages import RunFailure
from .tokens import bearer_headers

TIMEOUT_SECONDS = 15.0
RETRY_DELAYS = (0.5, 1.0)


class ToolResultError(Exception):
    """The tool answered with ``isError: true``; ``code`` is the tool's error code (for example ``NOT_FOUND``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def parse_result(name: str, is_error: bool, text: str) -> dict[str, Any]:
    try:
        body = json.loads(text) if text else {}
    except json.JSONDecodeError:
        body = None
    if is_error:
        if isinstance(body, dict) and "error" in body:
            raise ToolResultError(str(body["error"]), str(body.get("message", "")))
        raise ToolResultError("UPSTREAM_ERROR", text[:300] or f"{name} failed")
    if not isinstance(body, dict):
        raise ToolResultError("UPSTREAM_ERROR", f"{name} returned a non-object result")
    return body


class McpYardTools:
    """Yard tools over MCP (Azure Functions MCP extension, or the local MCP server on port 8084)."""

    def __init__(self, url: str, audience: str = "", timeout: float = TIMEOUT_SECONDS) -> None:
        self.url = url
        self.audience = audience
        self.timeout = timeout

    @asynccontextmanager
    async def _session(self, identity: str):  # type: ignore[no-untyped-def]
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = await bearer_headers(self.audience, identity)
        async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(self.timeout)) as http:
            async with streamable_http_client(self.url, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    yield session

    async def _call_once(self, name: str, args: dict[str, Any], identity: str) -> tuple[bool, str]:
        async with self._session(identity) as session:
            result = await session.call_tool(name, args)
        text = "".join(getattr(c, "text", "") for c in result.content or [])
        return bool(result.is_error), text

    async def call(self, name: str, args: dict[str, Any], *, identity: str) -> dict[str, Any]:
        failure: RunFailure | None = None
        for attempt in range(len(RETRY_DELAYS) + 1):
            if attempt:
                await asyncio.sleep(RETRY_DELAYS[attempt - 1])
            try:
                is_error, text = await asyncio.wait_for(self._call_once(name, args, identity), self.timeout)
            except TimeoutError:
                failure = RunFailure("UPSTREAM_TIMEOUT", f"yard tool {name} timed out after {self.timeout:g} s")
                continue
            except Exception as exc:  # noqa: BLE001 - transport errors are retried
                if _is_timeout(exc):
                    failure = RunFailure("UPSTREAM_TIMEOUT", f"yard tool {name} timed out")
                else:
                    failure = RunFailure("UPSTREAM_ERROR", f"yard tool {name} failed: {_describe(exc)}")
                continue
            return parse_result(name, is_error, text)
        assert failure is not None
        raise failure

    async def list_tools(self, *, identity: str) -> list[str]:
        async def _list() -> list[str]:
            async with self._session(identity) as session:
                tools = await session.list_tools()
            return sorted(t.name for t in tools.tools)

        return await asyncio.wait_for(_list(), self.timeout)


def _leaves(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaves(inner)]
    return [exc]


def _is_timeout(exc: BaseException) -> bool:
    return any(isinstance(e, TimeoutError) or "Timeout" in type(e).__name__ for e in _leaves(exc))


def _describe(exc: BaseException) -> str:
    leaf = _leaves(exc)[0]
    return f"{type(leaf).__name__}: {leaf}"[:300]
