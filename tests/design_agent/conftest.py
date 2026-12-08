"""Fixtures for the Design-Change Impact Agent tests: the app in-process and the a2a-sdk 1.3 client (06 §8.2)."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from a2a.client import ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from google.protobuf import struct_pb2
from google.protobuf.json_format import MessageToDict, ParseDict
from shipyard_common.auth import TokenValidator
from shipyard_common.config import get_settings

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
BASE_URL = "http://design-agent.test"
TENANT_ID = "00000000-0000-4000-8000-0000000000a1"
APP_ID_URI = "api://shipyard-enclave-test"
ENCLAVE_CLIENT_ID = "00000000-0000-4000-8000-0000000000b2"
ORCHESTRATOR_CLIENT_ID = "00000000-0000-4000-8000-0000000000c3"

A2ACall = Callable[[httpx.AsyncClient, dict[str, Any]], Awaitable[dict[str, Any]]]


@pytest.fixture
def agent_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """The local run of scripts/run_local.py (offline, local data, dev auth); yields ``LOCAL_STATE_DIR``."""
    state_dir = tmp_path / "state"
    env = {
        "PUBLIC_BASE_URL": BASE_URL,
        "LLM_MODE": "offline",
        "DATA_BACKEND": "local",
        "AUTH_MODE": "dev",
        "LOCAL_STATE_DIR": str(state_dir),
        "SHIPYARD_DATA_DIR": str(DATA_DIR),
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    for name in (
        "APPLICATIONINSIGHTS_CONNECTION_STRING",
        "AZURE_TENANT_ID",
        "API_AUDIENCE",
        "ALLOWED_CLIENT_IDS",
        "AZURE_OPENAI_ENDPOINT",
        "ENCLAVE_BLOB_ENDPOINT",
        "LLM_TIMEOUT_SECONDS",
        "SMALL_MODEL_DEPLOYMENT",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield state_dir
    get_settings.cache_clear()


@pytest.fixture
def entra_env(agent_env: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``AUTH_MODE=entra`` as configured in Azure (08 §7): enclave audiences and the Orchestrator as only caller."""
    monkeypatch.setenv("AUTH_MODE", "entra")
    monkeypatch.setenv("AZURE_TENANT_ID", TENANT_ID)
    monkeypatch.setenv("API_AUDIENCE", f"{APP_ID_URI},{ENCLAVE_CLIENT_ID}")
    monkeypatch.setenv("ALLOWED_CLIENT_IDS", ORCHESTRATOR_CLIENT_ID)
    get_settings.cache_clear()
    return agent_env


@pytest.fixture
def make_app(agent_env: Path) -> Callable[..., FastAPI]:
    """Builds the app from the current environment; ``validator`` replaces the tenant JWKS validator."""

    def build(validator: TokenValidator | None = None) -> FastAPI:
        get_settings.cache_clear()
        from shipyard_design_agent.app import create_app

        return create_app(validator=validator)

    return build


@pytest.fixture
async def drain() -> AsyncIterator[Callable[[], Awaitable[None]]]:
    """Waits for the background change summaries; also run at teardown so no task outlives the test loop."""
    from shipyard_design_agent.summary import drain_summaries

    yield drain_summaries
    await drain_summaries()


@pytest.fixture
def design_app(make_app: Callable[..., FastAPI]) -> FastAPI:
    return make_app()


@pytest.fixture
async def http(design_app: FastAPI, drain: Callable[[], Awaitable[None]]) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=design_app), base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def a2a_call() -> A2ACall:
    """Sends one data part exactly like the Orchestrator (06 §8.2) and returns the reply data part as a dict."""

    async def call(http_client: httpx.AsyncClient, data: dict[str, Any]) -> dict[str, Any]:
        client = await ClientFactory(ClientConfig(streaming=False, httpx_client=http_client)).create_from_url(
            f"{BASE_URL}/"
        )
        message = Message(
            message_id=str(uuid.uuid4()),
            role=Role.ROLE_USER,
            parts=[Part(data=ParseDict(data, struct_pb2.Value()), media_type="application/json")],
        )
        replies = [response async for response in client.send_message(SendMessageRequest(message=message))]
        assert len(replies) == 1
        assert replies[0].HasField("message")
        reply = replies[0].message
        assert reply.role == Role.ROLE_AGENT
        assert len(reply.parts) == 1
        assert reply.parts[0].media_type == "application/json"
        return MessageToDict(reply.parts[0].data)

    return call


@pytest.fixture
def send_a2a(http: httpx.AsyncClient, a2a_call: A2ACall) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
    async def send(data: dict[str, Any]) -> dict[str, Any]:
        return await a2a_call(http, data)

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


@pytest.fixture(scope="session")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def make_token(signing_key: rsa.RSAPrivateKey) -> Callable[..., str]:
    """An app-only v2 access token of the Orchestrator identity; ``None`` overrides remove a claim."""

    def build(key: rsa.RSAPrivateKey | None = None, **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
            "aud": APP_ID_URI,
            "tid": TENANT_ID,
            "iat": now,
            "nbf": now,
            "exp": now + 3600,
            "azp": ORCHESTRATOR_CLIENT_ID,
            "oid": "00000000-0000-4000-8000-0000000000d4",
            "roles": ["Impact.Read"],
        }
        claims.update(overrides)
        return jwt.encode(
            {name: value for name, value in claims.items() if value is not None},
            key or signing_key,
            algorithm="RS256",
        )

    return build


@pytest.fixture
def entra_app(entra_env: Path, signing_key: rsa.RSAPrivateKey, make_app: Callable[..., FastAPI]) -> FastAPI:
    settings = get_settings()
    validator = TokenValidator(settings.tenant_id, settings.audiences, signing_key=signing_key.public_key())
    return make_app(validator=validator)


@pytest.fixture
async def entra_http(
    entra_app: FastAPI, drain: Callable[[], Awaitable[None]]
) -> AsyncIterator[Callable[[str | None], httpx.AsyncClient]]:
    """Clients of the Entra-mode app; the argument is the bearer token (``None``: no Authorization header)."""
    clients: list[httpx.AsyncClient] = []

    def client(token: str | None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        created = httpx.AsyncClient(transport=httpx.ASGITransport(app=entra_app), base_url=BASE_URL, headers=headers)
        clients.append(created)
        return created

    yield client
    for created in clients:
        await created.aclose()
