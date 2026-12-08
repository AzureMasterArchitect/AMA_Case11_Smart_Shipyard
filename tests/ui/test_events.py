"""Server-sent events proxy of the BFF (Specification/06-interfaces.md sections 2.2 and 4.1)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from shipyard_ui.app import create_app

from tests.ui.support import RUN_ID, Backend, Tokens, dev_settings, error, fail, reply, sse_frame

EVENTS_PATH = f"/api/runs/{RUN_ID}/events"
UPSTREAM_PATH = f"/runs/{RUN_ID}/events"


class ControlledStream(httpx.AsyncByteStream):
    """An upstream event stream that the test feeds chunk by chunk (an exception ends it with that error)."""

    def __init__(self) -> None:
        self.chunks: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
        self.closed = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while (chunk := await self.chunks.get()) is not None:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    async def aclose(self) -> None:
        self.closed.set()


class AsgiCall:
    """Calls the ASGI app directly so the test sees every body chunk when it is sent (TestClient buffers)."""

    def __init__(self, app: FastAPI, path: str, headers: list[tuple[bytes, bytes]] | None = None) -> None:
        self.app = app
        self.sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.disconnected = asyncio.Event()
        self.scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},  # as uvicorn
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"testserver"), *(headers or [])],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }

    async def receive(self) -> dict[str, Any]:
        await self.disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: dict[str, Any]) -> None:
        await self.sent.put(message)

    def start(self) -> asyncio.Task[None]:
        return asyncio.create_task(self.app(self.scope, self.receive, self.send))

    async def next(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.sent.get(), timeout=5)


def streaming_backend(stream: ControlledStream) -> Backend:
    backend = Backend()
    backend.orchestrator.on(
        "GET",
        UPSTREAM_PATH,
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream),
    )
    return backend


def test_events_are_proxied_byte_for_byte_with_sse_headers(dev_client: TestClient, backend: Backend) -> None:
    """Covers: FR-14 (VAL-U15, VAL-I01)."""
    upstream = sse_frame(0, "run.started") + b": ping\n\n" + sse_frame(1, "agent.message")

    response = dev_client.get(EVENTS_PATH)

    assert response.status_code == 200
    assert response.content == upstream
    assert response.headers["content-type"] == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    [request] = backend.orchestrator.calls("GET", UPSTREAM_PATH)
    assert request.headers["accept"] == "text/event-stream"
    assert request.headers["accept-encoding"] == "identity"
    assert "last-event-id" not in request.headers
    assert "after" not in request.url.params
    assert "authorization" not in request.headers


@pytest.mark.parametrize(
    ("headers", "params", "upstream_header", "upstream_after"),
    [
        ({"Last-Event-ID": "7"}, {}, "7", None),
        ({}, {"after": "12"}, None, "12"),
        ({"Last-Event-ID": " 007 "}, {"after": "-1"}, "7", "-1"),
    ],
    ids=["last-event-id", "after", "both-normalised"],
)
def test_resume_position_is_forwarded(
    dev_client: TestClient,
    backend: Backend,
    headers: dict[str, str],
    params: dict[str, str],
    upstream_header: str | None,
    upstream_after: str | None,
) -> None:
    """Covers: FR-14 (VAL-U15)."""
    response = dev_client.get(EVENTS_PATH, headers=headers, params=params)

    assert response.status_code == 200
    [request] = backend.orchestrator.calls("GET", UPSTREAM_PATH)
    assert request.headers.get("last-event-id") == upstream_header
    assert request.url.params.get("after") == upstream_after


@pytest.mark.parametrize(
    ("headers", "params"),
    [({"Last-Event-ID": "abc"}, {}), ({"Last-Event-ID": "-5"}, {}), ({}, {"after": "1e3"}), ({}, {"after": "x"})],
    ids=["text-id", "negative-id", "float-after", "text-after"],
)
def test_invalid_resume_positions_are_rejected(
    dev_client: TestClient, backend: Backend, headers: dict[str, str], params: dict[str, str]
) -> None:
    """Covers: FR-14 (VAL-U15)."""
    response = dev_client.get(EVENTS_PATH, headers=headers, params=params)

    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_REQUEST"
    assert backend.journal == []


@pytest.mark.parametrize(
    ("handler", "status", "code"),
    [
        (error(404, "NOT_FOUND", f"Run {RUN_ID} not found"), 404, "NOT_FOUND"),
        (error(500, "INTERNAL", "boom"), 502, "UPSTREAM_ERROR"),
        (fail(httpx.ConnectError), 502, "UPSTREAM_ERROR"),
        (fail(httpx.ConnectTimeout), 504, "UPSTREAM_TIMEOUT"),
        (reply(204, content=b""), 502, "UPSTREAM_ERROR"),
    ],
    ids=["unknown-run", "5xx", "connect-error", "timeout", "unexpected-status"],
)
def test_stream_open_failures_are_error_responses(
    dev_client: TestClient, backend: Backend, handler: Any, status: int, code: str
) -> None:
    """Covers: FR-14, NFR-03 (VAL-U15)."""
    backend.orchestrator.on("GET", UPSTREAM_PATH, handler)

    response = dev_client.get(EVENTS_PATH)

    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    assert response.json()["error"] == code


def test_entra_mode_requires_a_signed_in_user_for_the_stream(
    entra_client: TestClient, backend: Backend, tokens: Tokens
) -> None:
    """Covers: FR-14, SEC-03 (VAL-U09, VAL-U15)."""
    assert entra_client.get(EVENTS_PATH).status_code == 401
    response = entra_client.get(EVENTS_PATH, headers=Tokens.header(tokens.user(roles=[])))

    assert response.status_code == 200
    assert "authorization" not in backend.orchestrator.requests[0].headers


async def test_events_are_relayed_as_they_arrive_and_pings_keep_the_stream_open() -> None:
    """Covers: FR-14, NFR-01 (VAL-U15, VAL-C03)."""
    stream = ControlledStream()
    backend = streaming_backend(stream)
    app = create_app(dev_settings(), orchestrator_transport=backend.orchestrator.transport)
    call = AsgiCall(app, EVENTS_PATH, headers=[(b"last-event-id", b"3")])
    task = call.start()

    start = await call.next()
    assert start["type"] == "http.response.start"
    assert start["status"] == 200
    assert (b"x-accel-buffering", b"no") in start["headers"]

    first = sse_frame(4, "risk.updated")
    await stream.chunks.put(first)
    assert (await call.next())["body"] == first  # delivered while the upstream is still open
    await stream.chunks.put(b": ping\n\n")
    assert (await call.next())["body"] == b": ping\n\n"
    second = sse_frame(5, "stage.changed", "agents_replan")
    await stream.chunks.put(second)
    assert (await call.next())["body"] == second
    assert not task.done()
    assert not stream.closed.is_set()

    await stream.chunks.put(None)  # the Orchestrator ends the stream after run.completed
    last = await call.next()
    assert last == {"type": "http.response.body", "body": b"", "more_body": False}
    await asyncio.wait_for(task, timeout=5)
    assert stream.closed.is_set()
    assert backend.orchestrator.requests[0].headers["last-event-id"] == "3"


async def test_browser_disconnect_closes_the_upstream_stream() -> None:
    """Covers: FR-14, NFR-03 (VAL-U15)."""
    stream = ControlledStream()
    backend = streaming_backend(stream)
    app = create_app(dev_settings(), orchestrator_transport=backend.orchestrator.transport)
    call = AsgiCall(app, EVENTS_PATH)
    task = call.start()
    assert (await call.next())["type"] == "http.response.start"
    await stream.chunks.put(sse_frame(0, "run.started"))
    await call.next()

    call.disconnected.set()

    await asyncio.wait_for(task, timeout=5)
    assert stream.closed.is_set()


async def test_an_upstream_read_error_ends_the_stream_cleanly_for_a_reconnect() -> None:
    """Covers: FR-14, NFR-03 (VAL-U15)."""
    stream = ControlledStream()
    backend = streaming_backend(stream)
    app = create_app(dev_settings(), orchestrator_transport=backend.orchestrator.transport)
    call = AsgiCall(app, EVENTS_PATH)
    task = call.start()
    await call.next()
    frame = sse_frame(0, "run.started")
    await stream.chunks.put(frame)
    assert (await call.next())["body"] == frame

    await stream.chunks.put(httpx.ReadTimeout("no ping for 45 s"))

    assert await call.next() == {"type": "http.response.body", "body": b"", "more_body": False}
    await asyncio.wait_for(task, timeout=5)
    assert stream.closed.is_set()
