"""A paused run survives a process restart: a new driver resumes it from the checkpoint (FR-11, ADR-04).

Covers: FR-11, FR-12 (VAL-I02).
"""

from __future__ import annotations

import pytest
from shipyard_common.config import Settings
from shipyard_common.contracts import PlannerDecision
from shipyard_orchestrator.runner import ApiError, RunDriver

from tests.orchestrator.support import (
    AFTER_DECISION,
    UNTIL_DECISION,
    Harness,
    assert_event_invariants,
    assert_milestones,
    first,
)


async def test_resume_from_checkpoint_in_a_new_driver(settings: Settings, harness: Harness) -> None:
    """Covers: FR-11 (VAL-I02)."""
    paused = await harness.start("CO-117", "run-test-restart")
    assert paused.status == "AWAITING_DECISION"
    assert paused.checkpoint_id and paused.pending_request_id == "decision-run-test-restart"
    before = [(e.seq, e.type) for e in harness.events(paused.run_id)]
    await harness.driver.close()

    restarted = RunDriver(settings)
    try:
        assert restarted.bus.history(paused.run_id) == []
        record = await Harness(restarted).decide(paused.run_id, "OPT-2")
        assert record.status == "COMPLETED"
        assert (record.decision, record.option_id) == ("APPROVE", "OPT-2")

        events = list(restarted.bus.history(paused.run_id))
        assert [(e.seq, e.type) for e in events[: len(before)]] == before, "the history is reloaded unchanged"
        assert events[len(before)].seq == before[-1][0] + 1, "seq continues after the restart"
        assert_milestones(events, [*UNTIL_DECISION, *AFTER_DECISION])
        assert_event_invariants(restarted, paused.run_id)
        completed = first(events, "run.completed").data
        assert (completed["outcome"], completed["lateDays"]) == ("committed", 0)
        assert first(events, "commit.completed").data["optionId"] == "OPT-2"
    finally:
        await restarted.close()


async def test_repeated_decision_is_idempotent(harness: Harness) -> None:
    """Covers: FR-11, FR-13 (VAL-I02)."""
    paused = await harness.start("CO-117", "run-test-repeat")
    response = await harness.commit(paused.run_id, "OPT-1")
    decision = harness.decision(paused, response)
    first_accept = await harness.driver.decide(paused.run_id, decision)
    assert first_accept.status == "RUNNING"
    await harness.driver.wait_idle()
    count = len(harness.events(paused.run_id))

    again = await harness.driver.decide(paused.run_id, decision)
    assert again.status == "COMPLETED"
    await harness.driver.wait_idle()
    assert len(harness.events(paused.run_id)) == count, "a repeated decision emits no events"
    assert len([e for e in harness.events(paused.run_id) if e.type == "decision.received"]) == 1


async def test_conflicting_or_invalid_decisions_are_refused(harness: Harness) -> None:
    """Covers: FR-11, FR-13 (VAL-I02)."""
    paused = await harness.start("CO-117", "run-test-refuse")
    proposal_id = paused.proposal_id
    assert proposal_id

    def decision(**updates: object) -> PlannerDecision:
        values: dict[str, object] = {
            "run_id": paused.run_id,
            "proposal_id": proposal_id,
            "option_id": "OPT-1",
            "decision": "APPROVE",
        }
        return PlannerDecision.model_validate({**values, **updates})

    with pytest.raises(ApiError) as unknown:
        await harness.driver.decide(paused.run_id, decision(option_id="OPT-9"))
    assert (unknown.value.status, unknown.value.code) == (400, "UNKNOWN_OPTION")

    with pytest.raises(ApiError) as other_proposal:
        await harness.driver.decide(paused.run_id, decision(proposal_id="prop-other-run"))
    assert (other_proposal.value.status, other_proposal.value.code) == (400, "INVALID_REQUEST")

    with pytest.raises(ApiError) as mismatch:
        await harness.driver.decide("run-test-elsewhere", decision())
    assert (mismatch.value.status, mismatch.value.code) == (400, "INVALID_REQUEST")

    with pytest.raises(ApiError) as missing:
        await harness.driver.decide("run-test-missing", decision(run_id="run-test-missing"))
    assert (missing.value.status, missing.value.code) == (404, "NOT_FOUND")

    record = await harness.decide(paused.run_id, "OPT-1")
    assert record.status == "COMPLETED"
    with pytest.raises(ApiError) as conflict:
        await harness.driver.decide(paused.run_id, decision(option_id="OPT-3"))
    assert (conflict.value.status, conflict.value.code) == (409, "RUN_NOT_AWAITING_DECISION")
