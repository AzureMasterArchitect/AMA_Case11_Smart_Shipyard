"""The Orchestrator HTTP API (06 section 2) on the real workflow, through an in-memory ASGI transport.

Covers: FR-02, FR-11, FR-12, FR-13, FR-14 (VAL-I01, VAL-I02).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from shipyard_orchestrator.app import create_app
from shipyard_orchestrator.runner import RunDriver

from tests.orchestrator.support import Harness

RUN_ID = "run-20261109-093000-ab12"


@pytest.fixture
async def client(driver: RunDriver) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(driver, startup_warmup=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://orchestrator") as http:
        yield http


def assert_error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["error"] == code
    assert body["message"]
    assert isinstance(body["details"], list)
    return body


def sse_events(text: str) -> list[tuple[int, str, dict[str, Any]]]:
    frames = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        frames.append((int(fields["id"]), fields["event"], json.loads(fields["data"])))
    return frames


async def start(client: httpx.AsyncClient, driver: RunDriver, change_order_id: str = "CO-117") -> dict[str, Any]:
    response = await client.post("/runs", json={"changeOrderId": change_order_id, "runId": RUN_ID})
    assert response.status_code == 202, response.text
    await driver.wait_idle()
    return response.json()


async def test_start_view_and_decide(client: httpx.AsyncClient, driver: RunDriver, harness: Harness) -> None:
    """Covers: FR-01, FR-10, FR-11, FR-13 (VAL-I01, VAL-I02)."""
    accepted = await start(client, driver)
    assert accepted == {"runId": RUN_ID, "status": "RUNNING", "eventsUrl": f"/runs/{RUN_ID}/events"}

    view = (await client.get(f"/runs/{RUN_ID}")).json()
    assert view["run"]["status"] == "AWAITING_DECISION"
    assert view["run"]["proposalId"] == "prop-20261109-093000-ab12"
    assert [o["optionId"] for o in view["proposal"]["options"]] == ["OPT-1", "OPT-2", "OPT-3"]

    decision = {"runId": RUN_ID, "proposalId": view["run"]["proposalId"], "decision": "APPROVE"}
    unknown = await client.post(f"/runs/{RUN_ID}/decision", json={**decision, "optionId": "OPT-7"})
    assert_error(unknown, 400, "UNKNOWN_OPTION")

    committed = await harness.commit(RUN_ID, "OPT-1")
    body = {**decision, "optionId": "OPT-1", "commitId": committed.commit_id, "decidedBy": "Dev Planner"}
    resumed = await client.post(f"/runs/{RUN_ID}/decision", json=body)
    assert resumed.status_code == 202
    assert resumed.json()["status"] == "RUNNING"
    await driver.wait_idle()

    done = (await client.get(f"/runs/{RUN_ID}")).json()["run"]
    assert (done["status"], done["hullStatus"], done["commitId"]) == ("COMPLETED", "amber", committed.commit_id)

    repeated = await client.post(f"/runs/{RUN_ID}/decision", json=body)
    assert (repeated.status_code, repeated.json()["status"]) == (202, "COMPLETED")
    conflict = await client.post(f"/runs/{RUN_ID}/decision", json={**body, "optionId": "OPT-2"})
    assert_error(conflict, 409, "RUN_NOT_AWAITING_DECISION")

    yard = (await client.get("/yard", params={"hullId": "H-2601"})).json()
    assert (yard["hullId"], yard["scheduleVersion"], yard["hull"]["status"]) == ("H-2601", 2, "amber")
    assert {a["activityId"] for a in yard["activities"]} >= {"A01", "A05", "A10", "A12"}
    assert yard["permits"]


async def test_start_errors(client: httpx.AsyncClient, driver: RunDriver) -> None:
    """Covers: FR-01 (VAL-I01)."""
    await start(client, driver, "CO-119")
    again = await client.post("/runs", json={"changeOrderId": "CO-119", "runId": RUN_ID})
    assert_error(again, 409, "RUN_EXISTS")

    invalid = await client.post("/runs", json={"changeOrderId": "CO-1", "runId": "RUN-UPPER"})
    body = assert_error(invalid, 400, "INVALID_REQUEST")
    assert {d.split(":")[0] for d in body["details"]} == {"changeOrderId", "runId"}
    not_json = await client.post("/runs", content=b"{", headers={"Content-Type": "application/json"})
    assert_error(not_json, 400, "INVALID_REQUEST")

    assert_error(await client.get("/runs/run-test-missing"), 404, "NOT_FOUND")
    assert_error(await client.get("/runs/run-test-missing/events"), 404, "NOT_FOUND")
    assert_error(await client.get("/no-such-route"), 404, "NOT_FOUND")
    assert_error(await client.get("/yard", params={"hullId": "H-9999"}), 404, "NOT_FOUND")
    assert_error(await client.get("/yard", params={"hullId": "not a hull"}), 404, "NOT_FOUND")


async def test_events_replay_with_last_event_id(client: httpx.AsyncClient, driver: RunDriver) -> None:
    """Covers: FR-14 (VAL-U15, VAL-I01)."""
    await start(client, driver, "CO-119")
    full = await client.get(f"/runs/{RUN_ID}/events")
    assert full.status_code == 200
    assert full.headers["content-type"].startswith("text/event-stream")
    assert full.headers["cache-control"] == "no-cache"
    frames = sse_events(full.text)
    assert [seq for seq, _, _ in frames] == list(range(len(frames)))
    assert frames[0][1] == "run.started"
    assert frames[-1][1] == "run.completed"
    assert all(data["seq"] == seq and data["type"] == kind for seq, kind, data in frames)

    last = frames[-1][0]
    tail = sse_events((await client.get(f"/runs/{RUN_ID}/events", headers={"Last-Event-ID": str(last - 2)})).text)
    assert [seq for seq, _, _ in tail] == [last - 1, last]
    after = sse_events((await client.get(f"/runs/{RUN_ID}/events", params={"after": last - 1})).text)
    assert [seq for seq, _, _ in after] == [last]

    bad = await client.get(f"/runs/{RUN_ID}/events", headers={"Last-Event-ID": "seven"})
    assert_error(bad, 400, "INVALID_REQUEST")


async def test_warmup_and_health(client: httpx.AsyncClient) -> None:
    """Covers: NFR-04 (VAL-C04)."""
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    warmup = (await client.post("/warmup")).json()
    failed = [c for c in warmup["components"] if not c["ok"]]
    assert failed == []
    assert warmup["ok"] is True
    names = {c["name"] for c in warmup["components"]}
    assert {"solver", "yard-tools", "design-agent"} <= names
