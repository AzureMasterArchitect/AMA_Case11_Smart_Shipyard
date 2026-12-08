"""Design-Change Impact Agent authentication (06 §1.5, §8.2): only the Orchestrator identity with Impact.Read."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from shipyard_common.config import get_settings
from shipyard_common.contracts import ErrorResponse

APP_ID_URI = "api://shipyard-enclave-test"
TENANT_ID = "00000000-0000-4000-8000-0000000000a1"
ENCLAVE_CLIENT_ID = "00000000-0000-4000-8000-0000000000b2"
ORCHESTRATOR_CLIENT_ID = "00000000-0000-4000-8000-0000000000c3"
HULL = "H-2601"
CO_117 = {
    "changeOrderId": "CO-117",
    "hullId": HULL,
    "items": [
        {"activityId": "A01", "durationDeltaDays": 7, "dockNeed": "NONE"},
        {"activityId": "A05", "durationDeltaDays": 3, "dockNeed": "DOCK-1"},
        {"activityId": "A10", "durationDeltaDays": 8, "dockNeed": "QUAY-1"},
    ],
}
ClientFor = Callable[[str | None], httpx.AsyncClient]
A2ACall = Callable[[httpx.AsyncClient, dict[str, Any]], Awaitable[dict[str, Any]]]


async def test_orchestrator_token_is_accepted(
    entra_http: ClientFor, make_token: Callable[..., str], a2a_call: A2ACall
) -> None:
    """Covers: SEC-05, SEC-09, FR-02 (VAL-C02, VAL-I01)."""
    reply = await a2a_call(entra_http(make_token()), {"changeOrderId": "CO-117", "hullId": HULL})

    assert reply == CO_117


async def test_v1_token_for_the_client_id_audience_is_accepted(
    entra_http: ClientFor, make_token: Callable[..., str], a2a_call: A2ACall
) -> None:
    """Covers: SEC-05, SEC-09 (VAL-C02)."""
    token = make_token(
        iss=f"https://sts.windows.net/{TENANT_ID}/", aud=ENCLAVE_CLIENT_ID, azp=None, appid=ORCHESTRATOR_CLIENT_ID
    )

    reply = await a2a_call(entra_http(token), {"changeOrderId": "CO-117", "hullId": HULL})

    assert reply == CO_117


@pytest.mark.parametrize(
    ("claims", "status", "message"),
    [
        (None, 401, "Missing bearer token"),
        ({"aud": "api://another-api"}, 401, "Invalid token"),
        ({"iat": int(time.time()) - 7200, "nbf": int(time.time()) - 7200, "exp": int(time.time()) - 3600}, 401, ""),
        ({"iss": "https://login.microsoftonline.com/00000000-0000-4000-8000-0000000000ff/v2.0"}, 401, "Invalid token"),
        ({"tid": "00000000-0000-4000-8000-0000000000ff"}, 401, "Invalid token: wrong tenant"),
        ({"scp": "Impact.Read"}, 403, "App-only token required"),
        ({"roles": ["Impact.Write"]}, 403, "Missing app role Impact.Read"),
        ({"roles": None}, 403, "Missing app role Impact.Read"),
        ({"azp": "00000000-0000-4000-8000-0000000000ee"}, 403, "Caller identity is not allowed"),
    ],
    ids=[
        "missing-token",
        "wrong-audience",
        "expired",
        "other-tenant-issuer",
        "other-tenant-claim",
        "delegated-token",
        "wrong-role",
        "no-role",
        "other-caller",
    ],
)
async def test_rejected_callers(
    entra_http: ClientFor,
    make_token: Callable[..., str],
    rpc_body: Callable[..., dict[str, Any]],
    claims: dict[str, Any] | None,
    status: int,
    message: str,
) -> None:
    """Covers: SEC-05, SEC-09 (VAL-C02)."""
    token = None if claims is None else make_token(**claims)

    response = await entra_http(token).post("/", json=rpc_body({"changeOrderId": "CO-117", "hullId": HULL}))

    assert response.status_code == status
    error = ErrorResponse.model_validate(response.json())
    assert error.error == ("UNAUTHORIZED" if status == 401 else "FORBIDDEN")
    assert error.message.startswith(message)
    assert "jsonrpc" not in response.json()
    if status == 401:
        assert response.headers["www-authenticate"] == "Bearer"


async def test_token_signed_by_another_key_is_rejected(
    entra_http: ClientFor, make_token: Callable[..., str], rpc_body: Callable[..., dict[str, Any]]
) -> None:
    """Covers: SEC-05, SEC-09 (VAL-C02)."""
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    response = await entra_http(make_token(key=other_key)).post(
        "/", json=rpc_body({"changeOrderId": "CO-117", "hullId": HULL})
    )

    assert response.status_code == 401
    assert ErrorResponse.model_validate(response.json()).message.startswith("Invalid token")


async def test_authentication_runs_before_jsonrpc_processing(entra_http: ClientFor) -> None:
    """Covers: SEC-09 (VAL-C02)."""
    response = await entra_http(None).post("/", content=b"{not json", headers={"Content-Type": "application/json"})

    assert response.status_code == 401
    assert ErrorResponse.model_validate(response.json()).error == "UNAUTHORIZED"


async def test_card_and_health_are_public_in_entra_mode(entra_http: ClientFor) -> None:
    """Covers: SEC-09, FR-02 (VAL-C02, VAL-I01)."""
    client = entra_http(None)

    card = await client.get("/.well-known/agent-card.json")
    health = await client.get("/healthz")

    assert card.status_code == 200
    scheme = card.json()["securitySchemes"]["entra"]["httpAuthSecurityScheme"]
    assert scheme["description"] == f"Microsoft Entra token for {APP_ID_URI} with app role Impact.Read"
    assert card.json()["securityRequirements"] == [{"schemes": {"entra": {}}}]
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("unset", "error"),
    [
        ("ALLOWED_CLIENT_IDS", "ALLOWED_CLIENT_IDS is required"),
        ("AZURE_TENANT_ID", "tenant_id and at least one audience are required"),
        ("API_AUDIENCE", "tenant_id and at least one audience are required"),
    ],
)
async def test_startup_requires_the_entra_configuration(
    entra_env: Path,
    make_app: Callable[..., FastAPI],
    monkeypatch: pytest.MonkeyPatch,
    unset: str,
    error: str,
) -> None:
    """Covers: SEC-09, SEC-01 (VAL-C02)."""
    monkeypatch.delenv(unset)
    app = make_app()

    with pytest.raises(ValueError, match=error):
        async with app.router.lifespan_context(app):
            pass


async def test_misconfigured_authentication_fails_closed(
    entra_env: Path, make_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch, rpc_body: Callable[..., Any]
) -> None:
    """Covers: SEC-09 (VAL-C02)."""
    monkeypatch.delenv("AZURE_TENANT_ID")
    app = make_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://design-agent.test") as client:
        response = await client.post("/", json=rpc_body({"changeOrderId": "CO-117", "hullId": HULL}))

    assert response.status_code == 500
    assert ErrorResponse.model_validate(response.json()).error == "INTERNAL"


async def test_startup_requires_the_enclave_blob_endpoint(
    entra_env: Path, monkeypatch: pytest.MonkeyPatch, make_app: Callable[..., FastAPI]
) -> None:
    """Covers: SEC-05, DATA-01 (VAL-C01)."""
    monkeypatch.setenv("DATA_BACKEND", "azure")
    app = make_app()

    with pytest.raises(ValueError, match="ENCLAVE_BLOB_ENDPOINT"):
        async with app.router.lifespan_context(app):
            pass


def test_dev_auth_is_refused_with_azure_data(
    agent_env: Path, monkeypatch: pytest.MonkeyPatch, make_app: Callable[..., FastAPI]
) -> None:
    """Covers: SEC-05, SEC-09 (VAL-C02)."""
    monkeypatch.setenv("DATA_BACKEND", "azure")
    monkeypatch.setenv("ENCLAVE_BLOB_ENDPOINT", "https://stenc.blob.core.windows.net/")
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="AUTH_MODE=dev"):
        make_app()
