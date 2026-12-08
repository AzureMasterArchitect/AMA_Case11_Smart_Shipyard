"""Failure handling: an unrecoverable error ends the run with ``run.failed``; a partner failure does not.

Covers: FR-19, NFR-07 (VAL-I01, 06 section 6.4 "Failure", 07 section 2.8).
"""

from __future__ import annotations

import dataclasses
from typing import Any

import httpx
import pytest
from shipyard_common.contracts import SolverRequest
from shipyard_orchestrator.messages import RunFailure
from shipyard_orchestrator.runner import RunDriver

from tests.orchestrator.support import (
    UNTIL_DECISION,
    Harness,
    assert_event_invariants,
    assert_milestones,
    first,
)


class FakeImpact:
    url = "fake://design-change-agent"

    def __init__(self, outcome: BaseException | dict[str, Any]) -> None:
        self.outcome = outcome

    async def request(self, data: dict[str, Any]) -> dict[str, Any]:
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class FailingSolver:
    url = "fake://solver"

    async def solve(self, request: SolverRequest) -> dict[str, Any]:
        raise httpx.ConnectError("connection refused")

    async def health(self, timeout_s: float) -> str:
        return "down"


class FlakyPartners:
    """The painting partner is unreachable; the others answer as usual."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def url_for(self, persona: str) -> str:
        return self.inner.url_for(persona)

    async def send(self, persona: str, data: dict[str, Any]) -> dict[str, Any]:
        if persona == "painting":
            raise httpx.ReadTimeout("partner did not answer")
        return await self.inner.send(persona, data)


def replace_adapter(driver: RunDriver, **adapters: Any) -> None:
    driver.adapters = dataclasses.replace(driver.adapters, **adapters)


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (RunFailure("UPSTREAM_TIMEOUT", "design-change agent: timed out"), "UPSTREAM_TIMEOUT"),
        (RunFailure("UPSTREAM_ERROR", "design-change agent: 502 Bad Gateway"), "UPSTREAM_ERROR"),
        ({"changeOrderId": "CO-117", "hullId": "H-2601", "items": "not-a-list"}, "CONTRACT_VIOLATION"),
    ],
)
async def test_design_agent_failure_fails_the_run(harness: Harness, outcome: Any, code: str) -> None:
    """Covers: FR-02, FR-14 (VAL-I01)."""
    replace_adapter(harness.driver, impact=FakeImpact(outcome))
    record = await harness.start("CO-117", "run-test-impact-fails")
    assert record.status == "FAILED"
    assert record.error and record.error.startswith(f"{code}: ")

    events = harness.events(record.run_id)
    assert_milestones(events, ["run.started", "a2a.response:design-change-agent", "run.failed"])
    assert_event_invariants(harness.driver, record.run_id)
    failed = events[-1]
    assert failed.level == "error"
    assert (failed.data["code"], failed.data["failedStage"]) == (code, "change_lands")
    assert first(events, "a2a.response", target="design-change-agent").level == "warning"


async def test_solver_failure_fails_the_run_in_ranked_recovery(harness: Harness) -> None:
    """Covers: FR-08, FR-14 (VAL-I01)."""
    replace_adapter(harness.driver, solver=FailingSolver())
    record = await harness.start("CO-117", "run-test-solver-fails")
    assert record.status == "FAILED"

    events = harness.events(record.run_id)
    assert_milestones(events, [*UNTIL_DECISION[:6], "run.failed"])
    assert_event_invariants(harness.driver, record.run_id)
    assert (events[-1].data["code"], events[-1].data["failedStage"]) == ("UPSTREAM_ERROR", "ranked_recovery")
    assert not [e for e in events if e.type in ("options.ready", "decision.requested")]


async def test_unreachable_partner_falls_back_to_contract_terms(harness: Harness) -> None:
    """Covers: FR-05, NFR-03 (VAL-I01)."""
    replace_adapter(harness.driver, partners=FlakyPartners(harness.driver.adapters.partners))
    record = await harness.start("CO-117", "run-test-partner-down")
    assert record.status == "AWAITING_DECISION", "a partner failure never fails the run"

    events = harness.events(record.run_id)
    painting = first(events, "a2a.response", target="partner:painting")
    assert painting.level == "warning"
    assert "ReadTimeout" in painting.data["error"]
    assert_milestones(events, UNTIL_DECISION)
    assert_event_invariants_without_terminal(events)


def assert_event_invariants_without_terminal(events: list[Any]) -> None:
    assert [e.seq for e in events] == list(range(len(events)))
    assert not [e for e in events if e.type in ("run.completed", "run.failed")]
