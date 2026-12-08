"""Constraint solver HTTP API (06 §8.1): golden options, validation errors, health and responsiveness."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from shipyard_common.contracts import SolverResponse

STRATEGIES = ["resequence_overtime", "dock_swap", "absorb"]


def _options(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {option["strategy"]: option for option in body["options"]}


def test_solve_co117_golden_options(client: TestClient, golden_request: Callable[[str], dict[str, Any]]) -> None:
    """Covers: FR-08, NFR-02 (VAL-U07)."""
    response = client.post("/solve", json=golden_request("CO-117"))

    assert response.status_code == 200, response.text
    body = response.json()
    SolverResponse.model_validate(body)
    assert body["hullId"] == "H-2601"
    assert body["daysAtRisk"] == 11
    assert [o["strategy"] for o in body["options"]] == STRATEGIES
    options = _options(body)
    expected = {
        "resequence_overtime": (8, 3, 336_000, 1.0, "2027-01-06"),
        "dock_swap": (11, 0, 490_000, 0.833, "2027-01-03"),
        "absorb": (5, 6, 0, 1.0, "2027-01-09"),
    }
    for strategy, (recovered, late, cost, adherence, delivery) in expected.items():
        option = options[strategy]
        assert option["feasible"] is True
        assert option["daysRecovered"] == recovered, strategy
        assert option["lateDays"] == late, strategy
        assert option["addedCostUsd"] == cost, strategy
        assert option["dockAdherence"] == adherence, strategy
        assert option["projectedDeliveryDate"] == delivery, strategy
        assert sum(item["amountUsd"] for item in option.get("costItems", [])) == cost
    resequence_items = {(i["kind"], i["amountUsd"]) for i in options["resequence_overtime"]["costItems"]}
    assert resequence_items == {("overtime", 240_000), ("partner_counter_offer", 96_000)}
    assert options["dock_swap"]["dockBookingsChanged"] == 1


def test_solve_co118_golden_options(client: TestClient, golden_request: Callable[[str], dict[str, Any]]) -> None:
    """Covers: FR-08, NFR-02 (VAL-U07)."""
    response = client.post("/solve", json=golden_request("CO-118"))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["daysAtRisk"] == 5
    options = _options(body)
    expected = {
        "resequence_overtime": (5, 0, 96_000, 1.0, "2027-01-02"),
        "absorb": (4, 1, 0, 1.0, "2027-01-04"),
        "dock_swap": (5, 0, 450_000, 0.833, "2026-12-31"),
    }
    for strategy, (recovered, late, cost, adherence, delivery) in expected.items():
        option = options[strategy]
        assert (option["daysRecovered"], option["lateDays"], option["addedCostUsd"]) == (recovered, late, cost)
        assert option["dockAdherence"] == adherence
        assert option["projectedDeliveryDate"] == delivery


def test_solve_is_deterministic_and_keeps_strategy_order(
    client: TestClient, golden_request: Callable[[str], dict[str, Any]]
) -> None:
    """Covers: NFR-02, FR-08 (VAL-U07)."""
    request = golden_request("CO-117") | {"strategies": ["absorb", "resequence_overtime"]}

    first = client.post("/solve", json=request).json()
    second = client.post("/solve", json=request).json()

    assert [o["strategy"] for o in first["options"]] == ["absorb", "resequence_overtime"]
    strip = [{k: v for k, v in o.items() if k != "stats"} for o in first["options"]]
    assert strip == [{k: v for k, v in o.items() if k != "stats"} for o in second["options"]]


def test_solve_rejects_unknown_and_missing_fields(
    client: TestClient, golden_request: Callable[[str], dict[str, Any]]
) -> None:
    """Covers: FR-08, NFR-09 (VAL-U07)."""
    request = golden_request("CO-117") | {"unexpectedField": 1}
    del request["runId"]

    response = client.post("/solve", json=request)

    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "INVALID_REQUEST"
    assert any(d.startswith("runId:") for d in body["details"]), body["details"]
    assert any(d.startswith("unexpectedField:") for d in body["details"]), body["details"]


def test_solve_rejects_costs_that_are_not_whole_thousands(
    client: TestClient, golden_request: Callable[[str], dict[str, Any]]
) -> None:
    """Covers: FR-08, NFR-02 (VAL-U07)."""
    request = golden_request("CO-117")
    request["costModel"]["lateDayCostUsd"] = 1_050_500

    response = client.post("/solve", json=request)

    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_REQUEST"
    assert "multiples of USD 1,000" in response.json()["message"]


def test_solve_rejects_malformed_json(client: TestClient) -> None:
    """Covers: FR-08 (VAL-U07)."""
    response = client.post("/solve", content=b"{not json", headers={"content-type": "application/json"})

    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_REQUEST"


def test_unexpected_solver_failure_returns_internal_error(
    client: TestClient, golden_request: Callable[[str], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers: FR-08 (VAL-U07)."""

    def broken(_request: Any) -> None:
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr("shipyard_solver.app.solve", broken)
    response = client.post("/solve", json=golden_request("CO-117"))

    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "INTERNAL"
    assert "secret internal detail" not in response.text


def test_healthz_reports_ortools_version(client: TestClient) -> None:
    """Covers: NFR-04 (VAL-C01)."""
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "ortools": "9.15.6755"}


def test_unknown_route_returns_error_response(client: TestClient) -> None:
    """Covers: NFR-09 (VAL-S02)."""
    response = client.get("/nope")

    assert response.status_code == 404
    assert response.json()["error"] == "NOT_FOUND"
    assert client.get("/solve").json()["error"] == "INVALID_REQUEST"


async def test_solve_runs_in_worker_thread(
    golden_request: Callable[[str], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers: NFR-01, NFR-04 (VAL-C04)."""
    from shipyard_common.solver_core import solve as real_solve
    from shipyard_solver.app import create_app

    release = threading.Event()

    def slow_solve(request: Any) -> Any:
        release.wait(timeout=10)
        return real_solve(request)

    monkeypatch.setattr("shipyard_solver.app.solve", slow_solve)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://solver.test") as http:
        solving = asyncio.create_task(http.post("/solve", json=golden_request("CO-119"), timeout=60))
        await asyncio.sleep(0.05)
        health = await asyncio.wait_for(http.get("/healthz"), timeout=5)
        assert health.status_code == 200
        assert not solving.done()
        release.set()
        response = await solving
    assert response.status_code == 200
    assert response.json()["daysAtRisk"] == 0
