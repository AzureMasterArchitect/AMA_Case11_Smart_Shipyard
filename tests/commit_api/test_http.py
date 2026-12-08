"""HTTP layer of the Commit API: token checks per route, ErrorResponse bodies, local ASGI app and function_app.py.

Tokens are signed with a locally generated RSA key passed to ``TokenValidator(signing_key=...)``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import jwt
import pytest
from commit_api.handlers import CommitApi, HttpResult
from commit_api.local_app import create_app
from commit_api.service import CommitService
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from shipyard_common.auth import TokenValidator
from shipyard_common.config import Settings
from shipyard_common.contracts import CommitResponse, ErrorResponse, LedgerResponse, Permit, Proposal, ResetResponse

RUN_ID = "run-20261109-093000-ab12"  # default run of the make_proposal fixture
TENANT = "11111111-1111-1111-1111-111111111111"
API_CLIENT_ID = "22222222-2222-2222-2222-222222222222"
API_URI = "api://shipyard-api-abc123"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{TRACE_ID}-00f067aa0ba902b7-01"
FUNCTION_APP = Path(__file__).resolve().parents[2] / "src" / "commit_api" / "function_app.py"

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(
    *,
    scp: str | None = "Schedule.Commit",
    roles: list[str] | None = None,
    aud: str = API_CLIENT_ID,
    expires_in: int = 3600,
    key: Any = _KEY,
    name: str = "Pat Planner",
    oid: str = "7d1c6a52-0000-4000-8000-00000000a001",
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "aud": aud,
        "tid": TENANT,
        "oid": oid,
        "name": name,
        "azp": "33333333-3333-3333-3333-333333333333",
        "roles": ["Planner"] if roles is None else roles,
        "iat": now - 10,
        "nbf": now - 10,
        "exp": now + expires_in,
    }
    if scp is not None:
        claims["scp"] = scp
    return "Bearer " + jwt.encode(claims, key, algorithm="RS256")


def commit_body(decision: str = "APPROVE", option_id: str | None = "OPT-1", **extra: Any) -> dict[str, Any]:
    body = {"runId": RUN_ID, "proposalId": "prop-20261109-093000-ab12", "decision": decision, **extra}
    if option_id is not None:
        body["optionId"] = option_id
    return body


@pytest.fixture
def entra_settings(settings: Settings) -> Settings:
    return dataclasses.replace(settings, auth_mode="entra", tenant_id=TENANT, api_audience=f"{API_URI},{API_CLIENT_ID}")


@pytest.fixture
def entra_api(entra_settings: Settings, service: CommitService) -> CommitApi:
    validator = TokenValidator(TENANT, entra_settings.audiences, signing_key=_KEY.public_key())
    return CommitApi(entra_settings, service=service, validator=validator)


@pytest.fixture
def dev_api(settings: Settings, service: CommitService) -> CommitApi:
    return CommitApi(settings, service=service)


def assert_error(result: HttpResult, status: int, code: str) -> ErrorResponse:
    assert result.status == status, result.body
    error = ErrorResponse.model_validate(result.body)
    assert error.error == code
    assert "Traceback" not in error.message
    return error


def test_missing_token_is_401(entra_api: CommitApi, make_proposal: Callable[..., Proposal]) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    make_proposal()

    result = entra_api.commit(json.dumps(commit_body()), {})

    error = assert_error(result, 401, "UNAUTHORIZED")
    assert error.message == "Missing bearer token"
    assert result.headers["WWW-Authenticate"] == "Bearer"
    assert entra_api.service().ledger_rows(RUN_ID).rows == []


@pytest.mark.parametrize(
    "authorization",
    [
        token(aud="api://some-other-api"),
        token(expires_in=-3600),
        token(key=_OTHER_KEY),
        "Bearer not-a-jwt",
        "Basic dXNlcjpwYXNz",
    ],
    ids=["wrong-audience", "expired", "wrong-signature", "malformed", "not-bearer"],
)
def test_invalid_tokens_are_401(
    authorization: str, entra_api: CommitApi, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    make_proposal()

    result = entra_api.commit(json.dumps(commit_body()), {"Authorization": authorization})

    assert_error(result, 401, "UNAUTHORIZED")
    assert entra_api.service().ledger_rows(RUN_ID).rows == []


@pytest.mark.parametrize(
    ("authorization", "message"),
    [
        (token(scp=None, roles=["Planner", "SafetyOfficer"]), "Delegated user token required"),
        (token(roles=[]), "Missing app role Planner"),
        (token(scp="user_impersonation"), "Missing scope Schedule.Commit"),
    ],
    ids=["app-only", "no-role", "no-scope"],
)
def test_tokens_without_delegated_scope_and_role_are_403(
    authorization: str, message: str, entra_api: CommitApi, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    make_proposal()

    result = entra_api.commit(json.dumps(commit_body()), {"authorization": authorization})

    error = assert_error(result, 403, "FORBIDDEN")
    assert error.message.startswith(message)
    assert entra_api.service().ledger_rows(RUN_ID).rows == []


def test_planner_token_commits_with_the_users_identity(
    entra_api: CommitApi, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: SEC-03, FR-12 (VAL-U09, VAL-U10)."""
    make_proposal()

    result = entra_api.commit(
        json.dumps(commit_body()).encode(), {"Authorization": token(), "traceparent": TRACEPARENT}
    )

    assert result.status == 200, result.body
    response = CommitResponse.model_validate(result.body)
    assert (response.schedule_version, response.hull_status, response.idempotent_replay) == (2, "amber", False)
    approval = response.ledger[1]
    assert (approval.actor_id, approval.actor_name) == ("7d1c6a52-0000-4000-8000-00000000a001", "Pat Planner")
    assert {row.trace_id for row in response.ledger} == {TRACE_ID}
    assert result.body["ledger"][0]["ledgerTransactionId"] == 1

    replay = entra_api.commit(commit_body(), {"Authorization": token()})
    assert replay.status == 200 and replay.body["idempotentReplay"] is True


def test_ledger_and_reset_routes_require_the_planner(
    entra_api: CommitApi, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: SEC-03, FR-15, FR-16 (VAL-U09, VAL-U11)."""
    make_proposal()
    entra_api.commit(commit_body(), {"Authorization": token()})
    safety_officer = token(scp="Permit.Issue", roles=["SafetyOfficer"], name="Sam Safety")

    assert_error(entra_api.ledger(RUN_ID, {}), 401, "UNAUTHORIZED")
    assert_error(entra_api.ledger(RUN_ID, {"Authorization": safety_officer}), 403, "FORBIDDEN")
    assert_error(entra_api.reset({"Authorization": token(scp=None)}), 403, "FORBIDDEN")
    assert_error(entra_api.ledger("bad", {"Authorization": token()}), 400, "INVALID_REQUEST")

    ledger = entra_api.ledger(RUN_ID, {"Authorization": token()})
    assert ledger.status == 200
    assert [row.entry_type for row in LedgerResponse.model_validate(ledger.body).rows] == [
        "PROPOSAL",
        "APPROVAL",
        "COMMIT",
    ]

    reset = entra_api.reset({"Authorization": token()})
    assert reset.status == 200
    assert ResetResponse.model_validate(reset.body).reset_by == "Pat Planner"


def test_permit_issue_requires_the_safety_officer(entra_api: CommitApi) -> None:
    """Covers: SEC-04, FR-17 (VAL-U09)."""
    body = json.dumps({"zone": "DOCK-1/ER", "validFrom": "2026-12-14", "validTo": "2026-12-31"})
    safety_officer = token(scp="Permit.Issue", roles=["SafetyOfficer"], name="Sam Safety")

    assert_error(entra_api.issue_permit(body, {"Authorization": token()}), 403, "FORBIDDEN")
    assert_error(
        entra_api.issue_permit(body, {"Authorization": token(scp=None, roles=["SafetyOfficer"])}), 403, "FORBIDDEN"
    )
    assert_error(entra_api.issue_permit(body, {}), 401, "UNAUTHORIZED")

    result = entra_api.issue_permit(body, {"Authorization": safety_officer})

    assert result.status == 201, result.body
    permit = Permit.model_validate(result.body)
    assert (permit.permit_id, permit.issued_by, permit.status) == ("PTW-0454", "Sam Safety", "ACTIVE")


def test_dev_auth_needs_no_token(dev_api: CommitApi, make_proposal: Callable[..., Proposal]) -> None:
    """Covers: NFR-07, FR-12 (VAL-I03)."""
    make_proposal()

    result = dev_api.commit(commit_body(), {})

    assert result.status == 200, result.body
    assert result.body["ledger"][1]["actorName"] == "Local Developer (dev auth)"
    assert (
        dev_api.issue_permit({"zone": "SHOP-2", "validFrom": "2026-12-01", "validTo": "2026-12-02"}, {}).status == 201
    )


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (b"{not json", None),
        ("[]", None),
        ("", None),
        (json.dumps(commit_body(unexpected="x")), "unexpected"),
        (json.dumps(commit_body(runId="RUN 1")), "runId"),
        (json.dumps(commit_body(decision="MAYBE")), "decision"),
        (json.dumps(commit_body(comment="x" * 501)), "comment"),
    ],
    ids=["not-json", "array", "empty", "unknown-field", "bad-run-id", "bad-decision", "long-comment"],
)
def test_invalid_bodies_are_400(
    body: bytes | str, detail: str | None, dev_api: CommitApi, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    make_proposal()

    error = assert_error(dev_api.commit(body, {}), 400, "INVALID_REQUEST")

    if detail is not None:
        assert any(d.startswith(detail) for d in error.details), error.details


def test_service_errors_become_error_responses_with_the_trace_id(
    dev_api: CommitApi, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12, NFR-06 (VAL-U10, VAL-C05)."""
    make_proposal()
    headers = {"traceparent": TRACEPARENT}

    error = assert_error(dev_api.commit(commit_body(option_id="OPT-7"), headers), 400, "UNKNOWN_OPTION")
    assert error.trace_id == TRACE_ID
    assert_error(dev_api.commit(commit_body(proposalId="prop-unknown"), headers), 404, "NOT_FOUND")
    assert dev_api.commit(commit_body(), headers).status == 200
    conflict = assert_error(
        dev_api.commit(commit_body(decision="REJECT", option_id=None), headers), 409, "DECISION_CONFLICT"
    )
    assert conflict.trace_id == TRACE_ID


def test_unexpected_errors_are_500_without_internals(dev_api: CommitApi, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: FR-12 (VAL-U10)."""

    def boom(*_args: object) -> None:
        raise RuntimeError("secret connection detail")

    monkeypatch.setattr(dev_api.service(), "reset", boom)

    error = assert_error(dev_api.reset({}), 500, "INTERNAL")

    assert "secret" not in error.message


def test_entra_mode_without_configuration_is_500(settings: Settings, service: CommitService) -> None:
    """Covers: SEC-03 (VAL-U09)."""
    api = CommitApi(dataclasses.replace(settings, auth_mode="entra", tenant_id="", api_audience=""), service=service)

    assert_error(api.reset({"Authorization": token()}), 500, "INTERNAL")


def test_health_is_anonymous(entra_api: CommitApi) -> None:
    """Covers: NFR-04 (VAL-I03)."""
    assert entra_api.health() == HttpResult(200, {"status": "ok", "store": "local", "ledger": "sqlite"})


@pytest.fixture
def client(entra_api: CommitApi) -> Iterator[TestClient]:
    with TestClient(create_app(entra_api), base_url="http://127.0.0.1:8085") as test_client:
        yield test_client


def test_local_app_serves_the_same_routes(client: TestClient, make_proposal: Callable[..., Proposal]) -> None:
    """Covers: SEC-03, SEC-04, FR-12, FR-15 (VAL-U09, VAL-I03)."""
    make_proposal()
    planner = {"Authorization": token()}

    assert client.get("/api/health").json() == {"status": "ok", "store": "local", "ledger": "sqlite"}
    missing = client.post("/api/commit", json=commit_body())
    assert missing.status_code == 401 and missing.json()["error"] == "UNAUTHORIZED"
    assert missing.headers["www-authenticate"] == "Bearer"
    app_only = client.post("/api/commit", json=commit_body(), headers={"Authorization": token(scp=None)})
    assert app_only.status_code == 403 and app_only.json()["error"] == "FORBIDDEN"

    committed = client.post("/api/commit", json=commit_body(), headers=planner)
    assert committed.status_code == 200, committed.text
    assert committed.json()["scheduleVersion"] == 2
    ledger = client.get(f"/api/runs/{RUN_ID}/ledger", headers=planner)
    assert [row["entryType"] for row in ledger.json()["rows"]] == ["PROPOSAL", "APPROVAL", "COMMIT"]
    permit = client.post(
        "/api/ptw/permits",
        json={"zone": "DOCK-1/ER", "validFrom": "2026-12-14", "validTo": "2026-12-31"},
        headers={"Authorization": token(scp="Permit.Issue", roles=["SafetyOfficer"])},
    )
    assert permit.status_code == 201 and permit.json()["permitId"] == "PTW-0454"
    reset = client.post("/api/reset", headers=planner)
    assert reset.status_code == 200 and reset.json()["containers"]["permits"] == 4

    unknown = client.get("/api/nope")
    assert unknown.status_code == 404 and unknown.json()["error"] == "NOT_FOUND"


def load_function_app() -> ModuleType:
    name = "commit_api_function_app_under_test"
    spec = importlib.util.spec_from_file_location(name, FUNCTION_APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # pragma: no cover - depends on the installed azure-functions version
        sys.modules.pop(name, None)
        pytest.skip(f"function_app.py needs the Functions host: {exc}")
    return module


@pytest.fixture
def function_app(settings: Settings, dev_api: CommitApi, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    module = load_function_app()
    monkeypatch.setattr(module, "api", dev_api)
    yield module
    sys.modules.pop(module.__name__, None)


def test_function_app_registers_the_routes(function_app: ModuleType) -> None:
    """Covers: SEC-03, SEC-04 (VAL-U09)."""
    import azure.functions as func

    functions = {fn.get_function_name(): fn for fn in function_app.app.get_functions()}
    routes = {}
    for name, fn in functions.items():
        trigger = fn.get_trigger()
        routes[name] = (trigger.route, [str(getattr(m, "value", m)) for m in trigger.methods], trigger.auth_level)
    anonymous = func.AuthLevel.ANONYMOUS
    assert routes == {
        "commit": ("commit", ["POST"], anonymous),
        "ledger": ("runs/{runId}/ledger", ["GET"], anonymous),
        "reset": ("reset", ["POST"], anonymous),
        "issue_permit": ("ptw/permits", ["POST"], anonymous),
        "health": ("health", ["GET"], anonymous),
    }


def test_function_app_handlers_delegate_to_the_shared_layer(
    function_app: ModuleType, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12, FR-15, FR-17 (VAL-U10)."""
    import azure.functions as func

    make_proposal()
    functions = {fn.get_function_name(): fn.get_user_function() for fn in function_app.app.get_functions()}
    context = SimpleNamespace(trace_context=SimpleNamespace(trace_parent=TRACEPARENT, trace_state="", attributes={}))

    def call(name: str, request: func.HttpRequest) -> func.HttpResponse:
        handler = functions[name]
        result = handler(request) if name == "health" else handler(request, context)
        return asyncio.run(result) if asyncio.iscoroutine(result) else result

    health = call("health", func.HttpRequest("GET", "/api/health", body=b""))
    assert (health.status_code, json.loads(health.get_body())) == (
        200,
        {"status": "ok", "store": "local", "ledger": "sqlite"},
    )

    body = json.dumps(commit_body()).encode()
    committed = call("commit", func.HttpRequest("POST", "/api/commit", body=body, headers={}))
    assert committed.status_code == 200
    assert committed.mimetype == "application/json"
    payload = json.loads(committed.get_body())
    assert payload["commitId"] == "cmt-20261109-093000-ab12"
    assert {row["traceId"] for row in payload["ledger"]} == {TRACE_ID}

    ledger = call("ledger", func.HttpRequest("GET", "/api/runs/x/ledger", body=b"", route_params={"runId": RUN_ID}))
    assert len(json.loads(ledger.get_body())["rows"]) == 3

    bad = call("commit", func.HttpRequest("POST", "/api/commit", body=b"{}"))
    assert bad.status_code == 400 and json.loads(bad.get_body())["error"] == "INVALID_REQUEST"

    permit_body = json.dumps({"zone": "SHOP-2", "validFrom": "2026-12-01", "validTo": "2026-12-02"}).encode()
    permit = call("issue_permit", func.HttpRequest("POST", "/api/ptw/permits", body=permit_body))
    assert permit.status_code == 201 and json.loads(permit.get_body())["permitId"] == "PTW-0454"

    reset = call("reset", func.HttpRequest("POST", "/api/reset", body=b""))
    assert reset.status_code == 200


def test_function_app_defaults_the_data_dir_to_the_vendored_folder(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Covers: DATA-02, FR-16 (VAL-U11)."""
    from shipyard_common.config import get_settings

    package = tmp_path / "package"
    (package / "data" / "seed").mkdir(parents=True)
    copy = package / "function_app.py"
    copy.write_text(FUNCTION_APP.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.delenv("SHIPYARD_DATA_DIR")
    get_settings.cache_clear()
    name = "commit_api_function_app_vendored"
    spec = importlib.util.spec_from_file_location(name, copy)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        assert get_settings().seed_dir == package / "data" / "seed"
        assert module.api.settings.seed_dir == package / "data" / "seed"
    finally:
        get_settings.cache_clear()
