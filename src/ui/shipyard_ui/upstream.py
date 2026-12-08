"""HTTP clients for the Orchestrator API and the Commit API (Specification/06-interfaces.md section 4.1).

Error mapping: timeouts -> ``504 UPSTREAM_TIMEOUT``; connection and protocol errors and downstream
``5xx`` -> ``502 UPSTREAM_ERROR``; downstream ``4xx`` -> passed through unchanged.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .errors import ApiError, PassthroughError, upstream_error_summary

log = logging.getLogger("shipyard.ui.upstream")

ORCHESTRATOR_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
# The Commit API runs on Azure Functions (Flex Consumption): allow for a cold start.
COMMIT_API_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
# Warm-up checks every dependency with a 10 s timeout each; the yard snapshot calls MCP tools on Functions.
SLOW_ORCHESTRATOR_TIMEOUT = httpx.Timeout(60.0, connect=5.0)
DECISION_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
# The Orchestrator sends ": ping" every 15 s, so 45 s without a byte means the stream is dead.
SSE_TIMEOUT = httpx.Timeout(10.0, connect=5.0, read=45.0)


def raise_for_upstream(name: str, response: httpx.Response) -> None:
    """Returns for 2xx, raises ``PassthroughError`` for 4xx and ``ApiError`` (502) otherwise."""
    status = response.status_code
    if 200 <= status < 300:
        return
    if 400 <= status < 500:
        raise PassthroughError(name, response)
    summary = upstream_error_summary(response)
    details = [f"{name} returned HTTP {status}"] + ([summary] if summary else [])
    raise ApiError(502, "UPSTREAM_ERROR", f"{name} failed (HTTP {status})", details)


class Upstream:
    """One downstream service: an ``httpx.AsyncClient`` plus the BFF error mapping."""

    def __init__(
        self,
        name: str,
        base_url: str,
        setting: str,
        *,
        timeout: httpx.Timeout,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self.setting = setting
        self.base_url = base_url.strip().rstrip("/")
        self.client = httpx.AsyncClient(
            base_url=self.base_url or "http://unconfigured.invalid",
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

    def _require_url(self) -> None:
        if not self.base_url:
            raise ApiError(502, "UPSTREAM_ERROR", f"{self.name} is not configured", [f"Set {self.setting}."])

    def _transport_error(self, method: str, path: str, exc: httpx.HTTPError) -> ApiError:
        if isinstance(exc, httpx.TimeoutException):
            return ApiError(
                504, "UPSTREAM_TIMEOUT", f"{self.name} did not respond in time", [f"{method} {path}: timed out"]
            )
        return ApiError(
            502, "UPSTREAM_ERROR", f"{self.name} is unreachable", [f"{method} {path}: {type(exc).__name__}: {exc}"]
        )

    @staticmethod
    def _headers(token: str | None, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if extra:
            headers.update(extra)
        return headers

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
        token: str | None = None,
        http_timeout: httpx.Timeout | None = None,
    ) -> httpx.Response:
        """Sends a request. Transport failures raise ``ApiError``; HTTP error statuses are returned."""
        self._require_url()
        kwargs: dict[str, Any] = {"json": json, "params": params, "headers": self._headers(token)}
        if http_timeout is not None:
            kwargs["timeout"] = http_timeout
        try:
            return await self.client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            log.warning("%s %s %s failed: %s", self.name, method, path, type(exc).__name__)
            raise self._transport_error(method, path, exc) from exc

    async def call(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
        token: str | None = None,
        http_timeout: httpx.Timeout | None = None,
    ) -> httpx.Response:
        """Like ``request`` but maps HTTP error statuses (4xx passthrough, others 502)."""
        response = await self.request(method, path, json=json, params=params, token=token, http_timeout=http_timeout)
        raise_for_upstream(self.name, response)
        return response

    async def open_stream(
        self, path: str, *, headers: dict[str, str], params: dict[str, str], http_timeout: httpx.Timeout
    ) -> httpx.Response:
        """Opens a streaming GET (server-sent events). The caller must close the returned response."""
        self._require_url()
        request = self.client.build_request("GET", path, headers=headers, params=params, timeout=http_timeout)
        try:
            response = await self.client.send(request, stream=True)
        except httpx.HTTPError as exc:
            log.warning("%s GET %s (stream) failed: %s", self.name, path, type(exc).__name__)
            raise self._transport_error("GET", path, exc) from exc
        if response.status_code == 200:
            return response
        try:
            await response.aread()
        except httpx.HTTPError as exc:
            raise self._transport_error("GET", path, exc) from exc
        finally:
            await response.aclose()
        raise_for_upstream(self.name, response)
        raise ApiError(
            502, "UPSTREAM_ERROR", f"{self.name} returned an unexpected status", [f"HTTP {response.status_code}"]
        )

    async def aclose(self) -> None:
        await self.client.aclose()
