"""Authentication and authorization of the BFF routes (Specification/06-interfaces.md sections 1.5 and 4.1)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from shipyard_common.auth import dev_principal
from shipyard_ui.app import create_app

from tests.ui.support import (
    PLANNER_NAME,
    PLANNER_OID,
    RUN_ID,
    TENANT_ID,
    UI_CLIENT_ID,
    Backend,
    FakeObo,
    Tokens,
    decision_body,
    dev_settings,
    entra_settings,
    permit_body,
)

# (method, path, required app role or None for "signed in", JSON body)
ROUTES: list[tuple[str, str, str | None, Any]] = [
    ("GET", "/api/me", None, None),
    ("POST", "/api/runs", "Planner", {"changeOrderId": "CO-117"}),
    ("GET", f"/api/runs/{RUN_ID}", None, None),
    ("GET", f"/api/runs/{RUN_ID}/events", None, None),
    ("POST", f"/api/runs/{RUN_ID}/decision", "Planner", decision_body()),
    ("GET", f"/api/runs/{RUN_ID}/ledger", "Planner", None),
    ("POST", "/api/reset", "Planner", None),
    ("POST", "/api/permits", "SafetyOfficer", permit_body()),
    ("GET", "/api/yard", None, None),
    ("POST", "/api/warmup", "Planner", None),
]
ROLE_ROUTES = [route for route in ROUTES if route[2]]
SIGNED_IN_ROUTES = [route for route in ROUTES if not route[2]]
OTHER_ROLE = {"Planner": "SafetyOfficer", "SafetyOfficer": "Planner"}


def route_id(route: tuple[str, str, str | None, Any]) -> str:
    return f"{route[0]} {route[1].replace(RUN_ID, '{runId}')}"


def call(client: TestClient, route: tuple[str, str, str | None, Any], token: str | None = None) -> httpx.Response:
    method, path, _, payload = route
    headers = Tokens.header(token) if token else {}
    return client.request(method, path, json=payload, headers=headers)


def assert_error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["error"] == code
    assert body["message"]
    assert isinstance(body["details"], list)
    return body


@pytest.mark.parametrize("route", ROUTES, ids=route_id)
def test_api_routes_reject_requests_without_a_token(
    entra_client: TestClient, backend: Backend, obo: FakeObo, route: tuple[str, str, str | None, Any]
) -> None:
    """Covers: SEC-01, SEC-03 (VAL-U09)."""
    response = call(entra_client, route)

    assert_error(response, 401, "UNAUTHORIZED")
    assert response.headers["www-authenticate"] == "Bearer"
    assert backend.journal == []
    assert obo.requests == []


def _expired(tokens: Tokens) -> str:
    now = int(time.time())
    return tokens.sign({"scp": "user_impersonation", "roles": ["Planner"], "iat": now - 7200, "exp": now - 3600})


INVALID_TOKENS: dict[str, Callable[[Tokens], str]] = {
    "malformed": lambda tokens: "not-a-jwt",
    "foreign-signature": lambda tokens: tokens.sign(
        {"scp": "user_impersonation", "roles": ["Planner"]}, key=tokens.other_key
    ),
    "expired": _expired,
    "wrong-audience": lambda tokens: tokens.user(aud="api://some-other-api"),
    "wrong-issuer": lambda tokens: tokens.user(iss="https://login.microsoftonline.com/another-tenant/v2.0"),
    "wrong-tenant": lambda tokens: tokens.user(tid="99999999-9999-9999-9999-999999999999"),
}


@pytest.mark.parametrize("kind", sorted(INVALID_TOKENS))
def test_invalid_tokens_are_rejected_with_401(
    entra_client: TestClient, backend: Backend, tokens: Tokens, kind: str
) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    token = INVALID_TOKENS[kind](tokens)

    response = entra_client.post("/api/runs", json={"changeOrderId": "CO-117"}, headers=Tokens.header(token))

    assert_error(response, 401, "UNAUTHORIZED")
    assert response.headers["www-authenticate"] == "Bearer"
    assert backend.journal == []


def test_non_bearer_authorization_is_rejected(entra_client: TestClient) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    response = entra_client.get("/api/me", headers={"Authorization": "Basic dXNlcjpwYXNz"})

    assert_error(response, 401, "UNAUTHORIZED")


@pytest.mark.parametrize("route", ROLE_ROUTES, ids=route_id)
def test_role_routes_reject_users_without_the_role(
    entra_client: TestClient, backend: Backend, obo: FakeObo, tokens: Tokens, route: tuple[str, str, str | None, Any]
) -> None:
    """Covers: SEC-03, SEC-04, FR-16, FR-17 (VAL-U09, VAL-U11)."""
    role = route[2]
    assert role is not None
    token = tokens.user(roles=[OTHER_ROLE[role]])

    body = assert_error(call(entra_client, route, token), 403, "FORBIDDEN")

    assert role in body["message"]
    assert backend.journal == []
    assert obo.requests == []


@pytest.mark.parametrize("route", ROUTES, ids=route_id)
def test_app_only_tokens_are_rejected_with_403(
    entra_client: TestClient, backend: Backend, tokens: Tokens, route: tuple[str, str, str | None, Any]
) -> None:
    """Covers: SEC-02, SEC-03, SEC-04 (VAL-U09)."""
    token = tokens.app_only(roles=["Planner", "SafetyOfficer"])

    body = assert_error(call(entra_client, route, token), 403, "FORBIDDEN")

    assert "Delegated user token required" in body["message"]
    assert backend.journal == []


@pytest.mark.parametrize("route", ROUTES, ids=route_id)
def test_tokens_without_the_user_impersonation_scope_are_rejected(
    entra_client: TestClient, backend: Backend, tokens: Tokens, route: tuple[str, str, str | None, Any]
) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    token = tokens.user(roles=["Planner", "SafetyOfficer"], scp="Schedule.Commit")

    body = assert_error(call(entra_client, route, token), 403, "FORBIDDEN")

    assert "user_impersonation" in body["message"]
    assert backend.journal == []


@pytest.mark.parametrize("route", SIGNED_IN_ROUTES, ids=route_id)
def test_signed_in_routes_accept_users_without_app_roles(
    entra_client: TestClient, tokens: Tokens, route: tuple[str, str, str | None, Any]
) -> None:
    """Covers: FR-14, SEC-03 (VAL-U09)."""
    response = call(entra_client, route, tokens.user(roles=[]))

    assert response.status_code == 200, response.text


@pytest.mark.parametrize("route", ROLE_ROUTES, ids=route_id)
def test_role_routes_accept_users_with_the_role(
    entra_client: TestClient, obo: FakeObo, tokens: Tokens, route: tuple[str, str, str | None, Any]
) -> None:
    """Covers: FR-01, FR-12, FR-15, FR-16, FR-17, NFR-04 (VAL-U09)."""
    response = call(entra_client, route, tokens.user(roles=[route[2]]))

    assert response.status_code in (200, 201, 202), response.text
    for caller, _scope in obo.requests:
        assert caller.principal.name == PLANNER_NAME
        assert caller.token  # the incoming user token is the OBO user assertion


def test_me_returns_the_signed_in_user(entra_client: TestClient, tokens: Tokens) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    token = tokens.user(roles=["SafetyOfficer", "Planner"])

    response = entra_client.get("/api/me", headers=Tokens.header(token))

    assert response.status_code == 200
    assert response.json() == {"name": PLANNER_NAME, "objectId": PLANNER_OID, "roles": ["Planner", "SafetyOfficer"]}
    assert response.headers["cache-control"] == "no-store"


def test_v1_tokens_with_the_client_id_audience_are_accepted(entra_client: TestClient, tokens: Tokens) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    token = tokens.user(aud=UI_CLIENT_ID, iss=f"https://sts.windows.net/{TENANT_ID}/")

    response = entra_client.get("/api/me", headers=Tokens.header(token))

    assert response.status_code == 200, response.text


def test_body_is_validated_after_authentication(entra_client: TestClient, backend: Backend, tokens: Tokens) -> None:
    """Covers: SEC-03, FR-01 (VAL-U09)."""
    invalid = {"changeOrderId": "not-a-change-order"}

    assert entra_client.post("/api/runs", json=invalid).status_code == 401
    forbidden = entra_client.post("/api/runs", json=invalid, headers=Tokens.header(tokens.user(roles=[])))
    assert forbidden.status_code == 403
    response = entra_client.post("/api/runs", json=invalid, headers=Tokens.header(tokens.user()))
    body = assert_error(response, 400, "INVALID_REQUEST")
    assert any(detail.startswith("changeOrderId") for detail in body["details"])
    assert backend.journal == []


def test_dev_auth_uses_the_dev_principal_and_calls_the_commit_api_without_a_token() -> None:
    """Covers: NFR-07, FR-12 (VAL-I01)."""
    backend = Backend()
    app = create_app(
        dev_settings(),
        orchestrator_transport=backend.orchestrator.transport,
        commit_transport=backend.commit.transport,
    )
    with TestClient(app) as client:
        me = client.get("/api/me")
        decision = client.post(f"/api/runs/{RUN_ID}/decision", json=decision_body())
        permit = client.post("/api/permits", json=permit_body())

    principal = dev_principal()
    assert me.json() == {
        "name": principal.name,
        "objectId": principal.object_id,
        "roles": ["Planner", "SafetyOfficer"],
    }
    assert decision.status_code == 200, decision.text
    assert permit.status_code == 201, permit.text
    assert backend.commit.requests
    assert all("authorization" not in request.headers for request in backend.commit.requests)
    assert backend.orchestrator.calls("POST", f"/runs/{RUN_ID}/decision")


def test_missing_token_validation_settings_return_500_but_public_routes_work(backend: Backend) -> None:
    """Covers: SEC-01, NFR-04 (VAL-U09)."""
    app = create_app(
        entra_settings(tenant_id="", api_audience=""),
        orchestrator_transport=backend.orchestrator.transport,
        commit_transport=backend.commit.transport,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        me = client.get("/api/me", headers={"Authorization": "Bearer x.y.z"})
        health = client.get("/healthz")
        config = client.get("/api/config")

    body = assert_error(me, 500, "INTERNAL")
    assert "AZURE_TENANT_ID" in body["details"][0]
    assert health.status_code == 200
    assert config.status_code == 200
    assert backend.journal == []
