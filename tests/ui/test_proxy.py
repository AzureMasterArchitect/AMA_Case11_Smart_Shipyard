"""Run start, proxies and downstream error mapping of the BFF (Specification/06-interfaces.md sections 1.2-1.3, 4.1)."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from shipyard_common.auth import dev_principal
from shipyard_common.contracts import RUN_ID_PATTERN
from shipyard_ui.routes import new_run_id

from tests.ui.support import (
    PLANNER_NAME,
    RUN_ID,
    RUN_ID_REGEX,
    Backend,
    FakeObo,
    Tokens,
    body,
    error,
    fail,
    permit_body,
    reply,
    run_view,
)


def test_new_run_id_has_the_documented_format() -> None:
    """Covers: FR-01 (VAL-I01)."""
    run_id = new_run_id(datetime(2026, 11, 9, 9, 30, 0, tzinfo=UTC))

    assert re.fullmatch(r"run-20261109-093000-[0-9a-f]{4}", run_id)
    assert re.fullmatch(RUN_ID_PATTERN, run_id)


def test_new_run_id_uses_the_current_utc_time() -> None:
    """Covers: FR-01 (VAL-I01)."""
    before = datetime.now(UTC).replace(microsecond=0)
    run_id = new_run_id()
    after = datetime.now(UTC)

    assert re.fullmatch(RUN_ID_REGEX, run_id)
    stamp = datetime.strptime(run_id[4:19], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
    assert before <= stamp <= after


def test_start_run_generates_the_run_id_and_forwards_the_start_request(
    dev_client: TestClient, backend: Backend
) -> None:
    """Covers: FR-01, FR-14 (VAL-I01, VAL-I03)."""
    response = dev_client.post("/api/runs", json={"changeOrderId": "CO-118"})

    assert response.status_code == 202, response.text
    accepted = response.json()
    run_id = accepted["runId"]
    assert re.fullmatch(RUN_ID_REGEX, run_id)
    assert accepted == {"runId": run_id, "status": "RUNNING", "eventsUrl": f"/api/runs/{run_id}/events"}
    [request] = backend.orchestrator.calls("POST", "/runs")
    assert body(request) == {
        "changeOrderId": "CO-118",
        "hullId": "H-2601",
        "runId": run_id,
        "startedBy": dev_principal().name,
    }


def test_start_run_sets_started_by_to_the_signed_in_user(
    entra_client: TestClient, backend: Backend, tokens: Tokens
) -> None:
    """Covers: FR-01, SEC-03 (VAL-I01)."""
    response = entra_client.post("/api/runs", json={"changeOrderId": "CO-117"}, headers=Tokens.header(tokens.user()))

    assert response.status_code == 202, response.text
    [request] = backend.orchestrator.calls("POST", "/runs")
    assert body(request)["startedBy"] == PLANNER_NAME
    assert "authorization" not in request.headers  # the user token never leaves the BFF


def test_every_start_gets_a_new_run_id(dev_client: TestClient) -> None:
    """Covers: FR-01 (VAL-I03)."""
    first = dev_client.post("/api/runs", json={"changeOrderId": "CO-117"}).json()["runId"]
    second = dev_client.post("/api/runs", json={"changeOrderId": "CO-117"}).json()["runId"]

    assert first != second


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"changeOrderId": "CO-1"},
        {"changeOrderId": "CO-117", "runId": "run-chosen-by-the-client"},
        {"changeOrderId": "CO-117", "hullId": "H-9999"},
    ],
    ids=["missing", "bad-pattern", "client-run-id", "client-hull-id"],
)
def test_start_run_rejects_invalid_bodies(dev_client: TestClient, backend: Backend, payload: dict) -> None:
    """Covers: FR-01, SEC-06 (VAL-I01)."""
    response = dev_client.post("/api/runs", json=payload)

    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_REQUEST"
    assert response.json()["details"]
    assert backend.journal == []


def test_start_run_rejects_oversized_and_malformed_bodies(dev_client: TestClient, backend: Backend) -> None:
    """Covers: FR-01 (VAL-I01)."""
    huge = dev_client.post(
        "/api/runs", content=b"{" + b" " * 70_000 + b"}", headers={"content-type": "application/json"}
    )
    broken = dev_client.post("/api/runs", content=b"{not json", headers={"content-type": "application/json"})

    assert huge.status_code == 400
    assert broken.status_code == 400
    assert backend.journal == []


def test_get_run_relays_the_run_view(dev_client: TestClient, backend: Backend) -> None:
    """Covers: FR-10, FR-14 (VAL-I01)."""
    response = dev_client.get(f"/api/runs/{RUN_ID}")

    assert response.status_code == 200
    assert response.json() == run_view()
    assert backend.orchestrator.calls("GET", f"/runs/{RUN_ID}")


@pytest.mark.parametrize("path", ["/api/runs/RUN-1", "/api/runs/run-..%2F..%2Fyard", f"/api/runs/{RUN_ID}x!/ledger"])
def test_invalid_run_ids_are_rejected(dev_client: TestClient, backend: Backend, path: str) -> None:
    """Covers: FR-14, SEC-06 (VAL-I01)."""
    response = dev_client.get(path)

    assert response.status_code in (400, 404)
    assert response.json()["error"] in ("INVALID_REQUEST", "NOT_FOUND")
    assert backend.journal == []


def test_yard_and_warmup_are_proxied(dev_client: TestClient, backend: Backend) -> None:
    """Covers: FR-01, NFR-04 (VAL-C01)."""
    yard = dev_client.get("/api/yard")
    other_hull = dev_client.get("/api/yard", params={"hullId": "H-2602"})
    warmup = dev_client.post("/api/warmup")

    assert yard.json() == {"hullId": "H-2601", "scheduleVersion": 1}
    assert [r.url.params["hullId"] for r in backend.orchestrator.calls("GET", "/yard")] == ["H-2601", "H-2602"]
    assert other_hull.status_code == 200
    assert warmup.json() == {"ok": True, "components": []}
    assert backend.orchestrator.calls("POST", "/warmup")


def test_yard_rejects_invalid_hull_ids(dev_client: TestClient, backend: Backend) -> None:
    """Covers: SEC-06 (VAL-I01)."""
    response = dev_client.get("/api/yard", params={"hullId": "../../secrets"})

    assert response.status_code == 400
    assert backend.journal == []


def test_ledger_and_reset_use_the_schedule_commit_obo_token(
    entra_client: TestClient, backend: Backend, obo: FakeObo, tokens: Tokens
) -> None:
    """Covers: FR-15, FR-16, SEC-03 (VAL-U11, VAL-C03)."""
    headers = Tokens.header(tokens.user())

    ledger = entra_client.get(f"/api/runs/{RUN_ID}/ledger", headers=headers)
    reset = entra_client.post("/api/reset", headers=headers)

    assert ledger.status_code == 200
    assert [row["entryType"] for row in ledger.json()["rows"]] == ["PROPOSAL", "APPROVAL", "COMMIT"]
    assert reset.status_code == 200
    assert reset.json()["resetBy"] == PLANNER_NAME
    assert [scope for _, scope in obo.requests] == ["Schedule.Commit", "Schedule.Commit"]
    for request in backend.commit.requests:
        assert request.headers["authorization"] == "Bearer obo:Schedule.Commit"
    assert backend.orchestrator.requests == []


def test_issue_permit_uses_the_permit_issue_obo_token(
    entra_client: TestClient, backend: Backend, obo: FakeObo, tokens: Tokens
) -> None:
    """Covers: FR-17, SEC-04 (VAL-U09, VAL-C02)."""
    token = tokens.user(roles=["SafetyOfficer"], name="Sam Safety")

    response = entra_client.post("/api/permits", json=permit_body(), headers=Tokens.header(token))

    assert response.status_code == 201
    assert response.json() == {"permitId": "PTW-0460", "status": "ACTIVE"}
    [request] = backend.commit.calls("POST", "/api/ptw/permits")
    assert request.headers["authorization"] == "Bearer obo:Permit.Issue"
    assert body(request) == permit_body()
    [(caller, scope)] = obo.requests
    assert scope == "Permit.Issue"
    assert caller.principal.name == "Sam Safety"


@pytest.mark.parametrize(
    "payload",
    [
        permit_body(validFrom="28/11/2026"),
        permit_body(permitType="ANY_WORK"),
        permit_body(zone="X"),
        permit_body(runId="not a run"),
        permit_body(extra="field"),
    ],
    ids=["date", "type", "zone", "run-id", "extra-field"],
)
def test_issue_permit_validates_the_body(dev_client: TestClient, backend: Backend, payload: dict) -> None:
    """Covers: FR-17 (VAL-U09)."""
    response = dev_client.post("/api/permits", json=payload)

    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_REQUEST"
    assert backend.journal == []


def test_downstream_4xx_error_bodies_are_passed_through_unchanged(dev_client: TestClient, backend: Backend) -> None:
    """Covers: FR-17, FR-12 (VAL-U09)."""
    permit_error = error(400, "INVALID_REQUEST", "Unknown zone", ["zone: DOCK-9"])
    run_error = error(404, "NOT_FOUND", f"Run {RUN_ID} not found")
    backend.commit.on("POST", "/api/ptw/permits", permit_error)
    backend.orchestrator.on("GET", f"/runs/{RUN_ID}", run_error)

    permit = dev_client.post("/api/permits", json=permit_body(zone="DOCK-9"))
    run = dev_client.get(f"/api/runs/{RUN_ID}")

    assert permit.status_code == 400
    assert permit.content == permit_error(backend.commit.requests[-1]).content  # byte for byte
    assert permit.json()["traceId"] == "0" * 32
    assert run.status_code == 404
    assert run.content == run_error(backend.orchestrator.requests[-1]).content


ERROR_CASES: dict[str, tuple[Callable, int, str, str]] = {
    "5xx-error-response": (error(500, "INTERNAL", "boom"), 502, "UPSTREAM_ERROR", "INTERNAL: boom"),
    "5xx-html": (reply(503, content=b"<html>Service Unavailable</html>"), 502, "UPSTREAM_ERROR", "HTTP 503"),
    "connect-error": (fail(httpx.ConnectError), 502, "UPSTREAM_ERROR", "ConnectError"),
    "protocol-error": (fail(httpx.RemoteProtocolError), 502, "UPSTREAM_ERROR", "RemoteProtocolError"),
    "read-timeout": (fail(httpx.ReadTimeout), 504, "UPSTREAM_TIMEOUT", "timed out"),
    "connect-timeout": (fail(httpx.ConnectTimeout), 504, "UPSTREAM_TIMEOUT", "timed out"),
    "4xx-html": (reply(404, content=b"<html>Not Found</html>"), 404, "NOT_FOUND", "Not Found"),
    "unexpected-body": (reply(202, {"unexpected": True}), 502, "UPSTREAM_ERROR", "runId"),
}


@pytest.mark.parametrize("case", sorted(ERROR_CASES))
def test_orchestrator_failures_are_mapped_to_error_responses(
    dev_client: TestClient, backend: Backend, case: str
) -> None:
    """Covers: FR-01, NFR-03 (VAL-I01)."""
    handler, status, code, detail = ERROR_CASES[case]
    backend.orchestrator.on("POST", "/runs", handler)

    response = dev_client.post("/api/runs", json={"changeOrderId": "CO-117"})

    assert response.status_code == status, response.text
    payload = response.json()
    assert payload["error"] == code
    assert any(detail in line for line in payload["details"]), payload


@pytest.mark.parametrize("case", ["5xx-error-response", "connect-error", "read-timeout", "4xx-html"])
def test_commit_api_failures_are_mapped_to_error_responses(dev_client: TestClient, backend: Backend, case: str) -> None:
    """Covers: FR-15, NFR-03 (VAL-C03)."""
    handler, status, code, detail = ERROR_CASES[case]
    backend.commit.on("GET", f"/api/runs/{RUN_ID}/ledger", handler)

    response = dev_client.get(f"/api/runs/{RUN_ID}/ledger")

    assert response.status_code == status, response.text
    assert response.json()["error"] == code
    assert any(detail in line for line in response.json()["details"])


def test_unconfigured_downstream_urls_return_502(make_client: Callable[..., TestClient], backend: Backend) -> None:
    """Covers: NFR-04 (VAL-C01)."""
    client = make_client("dev", orchestrator_url="", commit_api_url="")

    start = client.post("/api/runs", json={"changeOrderId": "CO-117"})
    ledger = client.get(f"/api/runs/{RUN_ID}/ledger")

    assert start.status_code == 502
    assert start.json()["details"] == ["Set ORCHESTRATOR_URL."]
    assert ledger.status_code == 502
    assert ledger.json()["details"] == ["Set COMMIT_API_URL."]
    assert backend.journal == []
