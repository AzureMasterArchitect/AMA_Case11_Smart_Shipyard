"""Decision (commit) flow of the BFF (Specification/06-interfaces.md section 4.3).

Commit API first (with the on-behalf-of token), then the Orchestrator with up to three retries.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from shipyard_ui.errors import ApiError

from tests.ui.support import (
    COMMIT_ID,
    PLANNER_NAME,
    PROPOSAL_ID,
    RUN_ID,
    Backend,
    FakeObo,
    Tokens,
    body,
    commit_response,
    decision_body,
    error,
    fail,
    reply,
)

DECISION_PATH = f"/api/runs/{RUN_ID}/decision"
COMMIT_CALL = "commit POST /api/commit"
NOTIFY_CALL = f"orchestrator POST /runs/{RUN_ID}/decision"
ACCEPTED = reply(202, {"runId": RUN_ID, "status": "RUNNING"})


def test_approval_commits_first_and_then_notifies_the_orchestrator(
    entra_client: TestClient, backend: Backend, obo: FakeObo, tokens: Tokens, sleeps: list[float]
) -> None:
    """Covers: FR-12, FR-13, SEC-03 (VAL-U09, VAL-I01, VAL-C03)."""
    payload = decision_body(comment="Overtime approved by the yard manager")

    response = entra_client.post(DECISION_PATH, json=payload, headers=Tokens.header(tokens.user()))

    assert response.status_code == 200, response.text
    assert response.json() == commit_response()
    assert backend.journal == [COMMIT_CALL, NOTIFY_CALL]
    [commit] = backend.commit.requests
    assert commit.headers["authorization"] == "Bearer obo:Schedule.Commit"
    assert body(commit) == {
        "runId": RUN_ID,
        "proposalId": PROPOSAL_ID,
        "optionId": "OPT-1",
        "decision": "APPROVE",
        "comment": "Overtime approved by the yard manager",
    }
    [notify] = backend.orchestrator.requests
    assert "authorization" not in notify.headers
    assert body(notify) == {
        "runId": RUN_ID,
        "proposalId": PROPOSAL_ID,
        "optionId": "OPT-1",
        "decision": "APPROVE",
        "comment": "Overtime approved by the yard manager",
        "decidedBy": PLANNER_NAME,
        "commitId": COMMIT_ID,
    }
    [(caller, scope)] = obo.requests
    assert scope == "Schedule.Commit"
    assert caller.token and caller.principal.name == PLANNER_NAME
    assert sleeps == []


def test_rejection_follows_the_same_flow_without_an_option(dev_client: TestClient, backend: Backend) -> None:
    """Covers: FR-12, FR-13 (VAL-I01)."""
    backend.commit.on("POST", "/api/commit", reply(200, commit_response(decision="REJECT")))

    response = dev_client.post(DECISION_PATH, json=decision_body("REJECT", None, "Cost too high"))

    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "REJECT"
    assert response.json()["hullStatus"] == "red"
    assert backend.journal == [COMMIT_CALL, NOTIFY_CALL]
    assert "optionId" not in body(backend.commit.requests[0])
    notify = body(backend.orchestrator.requests[0])
    assert notify["decision"] == "REJECT"
    assert notify["commitId"] == COMMIT_ID
    assert "optionId" not in notify


@pytest.mark.parametrize(
    "failures",
    [
        [error(503, "UNAVAILABLE", "restarting")],
        [fail(httpx.ConnectError), reply(500, content=b"oops")],
        [fail(httpx.ReadTimeout), fail(httpx.RemoteProtocolError), error(502, "UPSTREAM_ERROR", "gateway")],
    ],
    ids=["one-5xx", "connect-error-then-5xx", "three-failures"],
)
def test_orchestrator_notification_is_retried_with_backoff(
    dev_client: TestClient, backend: Backend, sleeps: list[float], failures: list
) -> None:
    """Covers: FR-13, NFR-03 (VAL-I01, VAL-C04)."""
    backend.orchestrator.on("POST", f"/runs/{RUN_ID}/decision", *failures, ACCEPTED)

    response = dev_client.post(DECISION_PATH, json=decision_body())

    assert response.status_code == 200, response.text
    assert backend.journal == [COMMIT_CALL] + [NOTIFY_CALL] * (len(failures) + 1)
    assert sleeps == [0.5, 1.0, 2.0][: len(failures)]
    notifications = [body(request) for request in backend.orchestrator.requests]
    assert all(n == notifications[0] for n in notifications)


def test_notification_failure_after_three_retries_returns_502_with_the_commit_id(
    dev_client: TestClient, backend: Backend, sleeps: list[float]
) -> None:
    """Covers: FR-13, NFR-03 (VAL-I01)."""
    backend.orchestrator.on("POST", f"/runs/{RUN_ID}/decision", error(503, "UNAVAILABLE", "restarting"))

    response = dev_client.post(DECISION_PATH, json=decision_body())

    assert response.status_code == 502
    payload = response.json()
    assert payload["error"] == "UPSTREAM_ERROR"
    assert payload["details"][0] == f"commitId: {COMMIT_ID}"
    assert "UNAVAILABLE: restarting" in payload["details"][1]
    assert backend.journal == [COMMIT_CALL] + [NOTIFY_CALL] * 4
    assert sleeps == [0.5, 1.0, 2.0]


def test_orchestrator_4xx_is_not_retried(dev_client: TestClient, backend: Backend, sleeps: list[float]) -> None:
    """Covers: FR-13 (VAL-I01)."""
    backend.orchestrator.on("POST", f"/runs/{RUN_ID}/decision", error(409, "NOT_AWAITING_DECISION", "Run is done"))

    response = dev_client.post(DECISION_PATH, json=decision_body())

    assert response.status_code == 502
    assert response.json()["details"][0] == f"commitId: {COMMIT_ID}"
    assert "HTTP 409" in response.json()["details"][1]
    assert backend.journal == [COMMIT_CALL, NOTIFY_CALL]
    assert sleeps == []


@pytest.mark.parametrize(
    ("commit_failure", "status", "code"),
    [
        (error(409, "STALE_PROPOSAL", "The schedule changed since the proposal was made"), 409, "STALE_PROPOSAL"),
        (error(403, "FORBIDDEN", "Missing app role Planner"), 403, "FORBIDDEN"),
        (error(500, "INTERNAL", "ledger unavailable"), 502, "UPSTREAM_ERROR"),
        (fail(httpx.ConnectError), 502, "UPSTREAM_ERROR"),
        (fail(httpx.ReadTimeout), 504, "UPSTREAM_TIMEOUT"),
    ],
    ids=["stale-proposal", "forbidden", "5xx", "connect-error", "timeout"],
)
def test_commit_failure_stops_the_flow(
    dev_client: TestClient, backend: Backend, sleeps: list[float], commit_failure, status: int, code: str
) -> None:
    """Covers: FR-12, SEC-03 (VAL-U09, VAL-U10)."""
    backend.commit.on("POST", "/api/commit", commit_failure)

    response = dev_client.post(DECISION_PATH, json=decision_body())

    assert response.status_code == status, response.text
    assert response.json()["error"] == code
    assert backend.journal == [COMMIT_CALL]
    assert sleeps == []


def test_commit_api_error_bodies_reach_the_spa_unchanged(dev_client: TestClient, backend: Backend) -> None:
    """Covers: FR-12 (VAL-U10)."""
    stale = error(409, "STALE_PROPOSAL", "The schedule changed since the proposal was made", ["scheduleVersion: 2"])
    backend.commit.on("POST", "/api/commit", stale)

    response = dev_client.post(DECISION_PATH, json=decision_body())

    assert response.content == stale(backend.commit.requests[0]).content


def test_resubmitting_after_a_failed_notification_replays_the_commit(
    dev_client: TestClient, backend: Backend, sleeps: list[float]
) -> None:
    """Covers: FR-12, FR-13, NFR-03 (VAL-U10, VAL-I01)."""
    backend.orchestrator.on("POST", f"/runs/{RUN_ID}/decision", *[fail(httpx.ConnectError)] * 4, ACCEPTED)
    backend.commit.on(
        "POST",
        "/api/commit",
        reply(200, commit_response()),
        reply(200, commit_response(idempotent_replay=True)),
    )

    first = dev_client.post(DECISION_PATH, json=decision_body())
    second = dev_client.post(DECISION_PATH, json=decision_body())

    assert first.status_code == 502
    assert first.json()["details"][0] == f"commitId: {COMMIT_ID}"
    assert second.status_code == 200, second.text
    assert second.json()["idempotentReplay"] is True
    assert second.json()["commitId"] == COMMIT_ID
    assert backend.journal == [COMMIT_CALL] + [NOTIFY_CALL] * 4 + [COMMIT_CALL, NOTIFY_CALL]
    commits = [body(request) for request in backend.commit.requests]
    assert commits[0] == commits[1]
    assert body(backend.orchestrator.requests[-1])["commitId"] == COMMIT_ID


def test_obo_failure_stops_the_flow_before_the_commit(
    entra_client: TestClient, backend: Backend, obo: FakeObo, tokens: Tokens
) -> None:
    """Covers: FR-12, SEC-03 (VAL-U09)."""
    obo.error = ApiError(403, "FORBIDDEN", "Microsoft Entra refused the on-behalf-of token exchange", ["AADSTS65001"])

    response = entra_client.post(DECISION_PATH, json=decision_body(), headers=Tokens.header(tokens.user()))

    assert response.status_code == 403
    assert response.json()["details"] == ["AADSTS65001"]
    assert backend.journal == []


@pytest.mark.parametrize(
    "payload",
    [
        decision_body(decision="MAYBE"),
        {"optionId": "OPT-1", "decision": "APPROVE"},
        decision_body(comment="x" * 501),
        decision_body() | {"decidedBy": "someone else"},
        decision_body() | {"commitId": "cmt-forged"},
    ],
    ids=["decision", "missing-proposal", "long-comment", "decided-by", "commit-id"],
)
def test_invalid_decision_bodies_are_rejected(dev_client: TestClient, backend: Backend, payload: dict) -> None:
    """Covers: FR-12, SEC-03 (VAL-U09)."""
    response = dev_client.post(DECISION_PATH, json=payload)

    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_REQUEST"
    assert backend.journal == []
