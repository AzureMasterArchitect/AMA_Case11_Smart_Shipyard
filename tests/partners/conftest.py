"""Fixtures for the mock partner tests: the app in-process and the a2a-sdk 1.3 client (06 §8.3)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import pytest
from a2a.client import ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest
from fastapi import FastAPI
from google.protobuf import struct_pb2
from google.protobuf.json_format import MessageToDict, ParseDict
from shipyard_common import impact, planning, store
from shipyard_common.config import get_settings

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
BASE_URL = "http://partners.test"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def _golden_requests() -> dict[str, dict[str, Any]]:
    """The CO-117 work-package requests (05 §8), keyed by partner persona."""
    docs = {name: store.load_seed(DATA_DIR / "seed", name) for name in store.PLANNING_CONTAINERS}
    data = planning.PlanningData.from_documents(docs)
    enclave = DATA_DIR / "enclave"
    change_order = _read(enclave / "change-orders" / "CO-117.json")
    extracts = [_read(enclave / ref) for ref in change_order["designExtracts"]]
    delta = impact.derive_delta(change_order, extracts, _read(enclave / "work-type-map.json"))
    projection = planning.project(data, delta)
    return {
        data.subcontractors[wp.subcontractor_id].partner_key: planning.negotiation_request(data, wp, projection).dump()
        for wp in planning.affected_work_packages(data, projection)
    }


@pytest.fixture
def golden_requests() -> dict[str, dict[str, Any]]:
    return json.loads(json.dumps(_golden_requests()))


@pytest.fixture
def partners_app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    get_settings.cache_clear()
    from shipyard_partners.app import create_app

    app = create_app()
    get_settings.cache_clear()
    return app


@pytest.fixture
async def http(partners_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=partners_app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def send_a2a(http: httpx.AsyncClient) -> Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]:
    """Sends one data part to a persona exactly like the Orchestrator does and returns the reply data part."""

    async def send(persona: str, data: dict[str, Any]) -> dict[str, Any]:
        client = await ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create_from_url(
            f"{BASE_URL}/{persona}/"
        )
        message = Message(
            message_id=str(uuid.uuid4()),
            role=Role.ROLE_USER,
            parts=[Part(data=ParseDict(data, struct_pb2.Value()), media_type="application/json")],
        )
        replies = [response async for response in client.send_message(SendMessageRequest(message=message))]
        assert len(replies) == 1
        reply = replies[0].message
        assert reply.role == Role.ROLE_AGENT
        assert len(reply.parts) == 1
        assert reply.parts[0].media_type == "application/json"
        return MessageToDict(reply.parts[0].data)

    return send


@pytest.fixture
def rpc_body() -> Callable[..., dict[str, Any]]:
    """A raw A2A 1.0 JSON-RPC ``SendMessage`` body with one data part (06 §8.2)."""

    def build(data: Any, method: str = "SendMessage", parts: list[Any] | None = None) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": "req-1",
            "method": method,
            "params": {
                "message": {
                    "messageId": "msg-1",
                    "role": "ROLE_USER",
                    "parts": parts if parts is not None else [{"data": data, "mediaType": "application/json"}],
                }
            },
        }

    return build
