"""A2A JSON-RPC client that sends one data part and returns the reply's data part (06 sections 8.2-8.4).

The agent card is resolved once per URL (``<url>/.well-known/agent-card.json``) and cached. Through API
Management the card's interface URL is rewritten to the gateway, so JSON-RPC never bypasses APIM.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import httpx


class A2ACallError(Exception):
    """An A2A call failed. ``retryable`` is true for timeouts, transport errors and HTTP 5xx."""

    def __init__(self, message: str, *, timeout: bool = False, retryable: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout
        self.retryable = retryable or timeout


def _data_parts(response: Any) -> list[Any]:
    from a2a.helpers import get_data_parts

    if response.HasField("message"):
        return get_data_parts(response.message.parts)
    if response.HasField("task"):
        task = response.task
        parts: list[Any] = []
        for artifact in task.artifacts:
            parts.extend(get_data_parts(artifact.parts))
        if not parts and task.status.HasField("message"):
            parts.extend(get_data_parts(task.status.message.parts))
        return parts
    return []


def _classify(exc: BaseException) -> A2ACallError:
    from a2a.client import A2AClientError, A2AClientTimeoutError, AgentCardResolutionError

    if isinstance(exc, A2ACallError):
        return exc
    if isinstance(exc, A2AClientTimeoutError | httpx.TimeoutException | TimeoutError):
        return A2ACallError(f"timed out: {exc}", timeout=True)
    text = str(exc)
    if isinstance(exc, httpx.TransportError):
        return A2ACallError(f"transport error: {exc}", retryable=True)
    if isinstance(exc, AgentCardResolutionError):
        status = exc.status_code
        return A2ACallError(text[:500], retryable=status is None or status >= 500)
    if isinstance(exc, A2AClientError):
        retryable = text.startswith("HTTP Error 5") or text.startswith("Network communication error")
        return A2ACallError(text[:500], retryable=retryable)
    return A2ACallError(f"{type(exc).__name__}: {text}"[:500])


class A2ADataClient:
    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/") + "/"
        self._card: Any = None

    async def send(self, data: dict[str, Any], *, headers: dict[str, str], timeout_s: float) -> dict[str, Any]:
        try:
            return await asyncio.wait_for(self._send(data, headers, timeout_s), timeout_s)
        except Exception as exc:  # noqa: BLE001 - normalised into A2ACallError
            raise _classify(exc) from exc

    async def _send(self, data: dict[str, Any], headers: dict[str, str], timeout_s: float) -> dict[str, Any]:
        from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
        from a2a.helpers import new_data_part
        from a2a.types import Message, Role, SendMessageRequest

        async with httpx.AsyncClient(headers=headers, timeout=timeout_s) as http:
            if self._card is None:
                self._card = await A2ACardResolver(http, self.url).get_agent_card()
            client = ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create(self._card)
            message = Message(
                role=Role.ROLE_USER,
                parts=[new_data_part(data, media_type="application/json")],
                message_id=uuid4().hex,
            )
            async for response in client.send_message(SendMessageRequest(message=message)):
                parts = [p for p in _data_parts(response) if isinstance(p, dict)]
                if parts:
                    return parts[0]
        raise A2ACallError("the reply contains no data part")

    async def agent_card(self, *, headers: dict[str, str], timeout_s: float) -> dict[str, Any]:
        """Fetches the agent card (warm-up)."""
        async with httpx.AsyncClient(headers=headers, timeout=timeout_s) as http:
            response = await http.get(self.url + ".well-known/agent-card.json")
            response.raise_for_status()
            return response.json()


async def send_with_retries(
    client: A2ADataClient,
    data: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout_s: float,
    retries: int,
    delay: float,
) -> dict[str, Any]:
    error: A2ACallError | None = None
    for attempt in range(retries + 1):
        if attempt:
            await asyncio.sleep(delay)
        try:
            return await client.send(data, headers=headers, timeout_s=timeout_s)
        except A2ACallError as exc:
            error = exc
            if not exc.retryable:
                break
    assert error is not None
    raise error
