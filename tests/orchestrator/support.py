"""Helpers for the Orchestrator integration tests (VAL-I01, VAL-I02).

Every test runs the real Agent Framework workflow in offline LLM mode with local data and the in-process
adapters (Specification/03-architecture.md section 8): no network, no Azure, deterministic results.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from commit_api.service import CommitService, build_service
from shipyard_common.auth import dev_principal
from shipyard_common.contracts import (
    ActivityEvent,
    CommitRequest,
    CommitResponse,
    PlannerDecision,
    RunRecord,
    RunStartRequest,
)
from shipyard_orchestrator.runner import RunDriver

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"

# Remote endpoints that would switch an adapter away from its in-process implementation (07 section 9).
REMOTE_VARIABLES = (
    "DESIGN_AGENT_URL",
    "DESIGN_AGENT_AUDIENCE",
    "PARTNER_GATEWAY_URL",
    "KEY_VAULT_URI",
    "SOLVER_URL",
    "YARD_TOOLS_MCP_URL",
    "YARD_TOOLS_AUDIENCE",
    "COMMIT_API_URL",
    "ORCHESTRATOR_URL",
    "PUBLIC_BASE_URL",
    "AZURE_OPENAI_ENDPOINT",
    "CONTENT_SAFETY_ENDPOINT",
    "SEARCH_ENDPOINT",
    "COSMOS_ENDPOINT",
    "APPLICATIONINSIGHTS_CONNECTION_STRING",
)

# Milestone event types of 06 section 6.4; stage changes and A2A responses are keyed by their target.
MILESTONE_TYPES = frozenset(
    {
        "run.started",
        "risk.updated",
        "guardrail.flagged",
        "offer.rejected",
        "hold.applied",
        "options.ready",
        "decision.requested",
        "decision.received",
        "commit.completed",
        "run.completed",
        "run.failed",
    }
)
PARTNER_RESPONSES = frozenset(
    {"a2a.response:partner:welding", "a2a.response:partner:painting", "a2a.response:partner:outfitting"}
)
REPLAN_GROUP = PARTNER_RESPONSES | {"guardrail.flagged", "offer.rejected", "hold.applied"}
UNTIL_DECISION: list[str | frozenset[str]] = [
    "run.started",
    "a2a.response:design-change-agent",
    "risk.updated",
    "stage:agents_replan",
    REPLAN_GROUP,
    "stage:ranked_recovery",
    "options.ready",
    "stage:planner_commits",
    "decision.requested",
]
AFTER_DECISION: list[str | frozenset[str]] = [
    "decision.received",
    "commit.completed",
    "stage:done",
    "run.completed",
]


def milestone(event: ActivityEvent) -> str | None:
    if event.type == "stage.changed":
        return f"stage:{event.data['stage']}"
    if event.type == "a2a.response":
        return f"a2a.response:{event.data['target']}"
    return event.type if event.type in MILESTONE_TYPES else None


def assert_milestones(events: list[ActivityEvent], expected: list[str | frozenset[str]]) -> None:
    """Milestones in order; a ``frozenset`` step is a block whose events may come in any order (06 section 6.4)."""
    actual = [m for m in (milestone(e) for e in events) if m is not None]
    position = 0
    for step in expected:
        if isinstance(step, str):
            assert actual[position : position + 1] == [step], f"milestone {position}: expected {step}, got {actual}"
            position += 1
        else:
            block = actual[position : position + len(step)]
            assert sorted(block) == sorted(step), f"milestones {position}+: expected {sorted(step)}, got {actual}"
            position += len(step)
    assert actual[position:] == [], f"unexpected milestones after the sequence: {actual[position:]}"


def first(events: list[ActivityEvent], event_type: str, **data: Any) -> ActivityEvent:
    for event in events:
        if event.type == event_type and all(event.data.get(k) == v for k, v in data.items()):
            return event
    raise AssertionError(f"no {event_type} event with {data}")


def assert_event_invariants(driver: RunDriver, run_id: str) -> None:
    """``seq`` without gaps, one terminal event at the end and every event persisted (06 section 6)."""
    events = driver.bus.history(run_id)
    assert [e.seq for e in events] == list(range(len(events))), "seq must start at 0 without gaps"
    assert {e.run_id for e in events} == {run_id}
    terminal = [e for e in events if e.type in ("run.completed", "run.failed")]
    assert terminal == [events[-1]], "exactly one terminal event, and it is the last one"
    persisted = driver.store.list("runs", {"runId": run_id, "docType": "event"})
    assert sorted(d["seq"] for d in persisted) == [e.seq for e in events], "every event is persisted"


class Harness:
    """Starts runs and commits decisions in the order of the UI BFF: Commit API first, then the Orchestrator."""

    def __init__(self, driver: RunDriver) -> None:
        self.driver = driver
        self.commit_service: CommitService = build_service(driver.settings)

    async def start(self, change_order_id: str, run_id: str | None = None) -> RunRecord:
        run_id = run_id or f"run-test-{change_order_id.lower()}"
        await self.driver.start_run(RunStartRequest(change_order_id=change_order_id, run_id=run_id))
        await self.driver.wait_idle()
        record = await self.driver.read_record(run_id)
        assert record is not None
        return record

    async def commit(self, run_id: str, option_id: str | None, comment: str = "") -> CommitResponse:
        record = await self.driver.read_record(run_id)
        assert record is not None and record.proposal_id
        request = CommitRequest(
            run_id=run_id,
            proposal_id=record.proposal_id,
            option_id=option_id,
            decision="APPROVE" if option_id else "REJECT",
            comment=comment,
        )
        return await asyncio.to_thread(self.commit_service.commit, request, dev_principal(), record.trace_id)

    def decision(self, record: RunRecord, response: CommitResponse, comment: str = "") -> PlannerDecision:
        return PlannerDecision(
            run_id=record.run_id,
            proposal_id=record.proposal_id,
            option_id=response.option_id,
            decision=response.decision,
            comment=comment,
            decided_by="Dev Planner",
            commit_id=response.commit_id,
        )

    async def decide(self, run_id: str, option_id: str | None, comment: str = "") -> RunRecord:
        response = await self.commit(run_id, option_id, comment)
        record = await self.driver.read_record(run_id)
        assert record is not None
        await self.driver.decide(run_id, self.decision(record, response, comment))
        await self.driver.wait_idle()
        record = await self.driver.read_record(run_id)
        assert record is not None
        return record

    def events(self, run_id: str) -> list[ActivityEvent]:
        return list(self.driver.bus.history(run_id))
