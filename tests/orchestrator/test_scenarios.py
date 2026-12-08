"""End-to-end runs of the four demo paths through the real workflow (06 section 6.4, 05 section 8).

Covers: FR-01, FR-02, FR-03, FR-04, FR-05, FR-07, FR-08, FR-09, FR-10, FR-13, FR-14, FR-19, NFR-01, NFR-07
(VAL-I01, VAL-I03).
"""

from __future__ import annotations

import time

from tests.orchestrator.support import (
    AFTER_DECISION,
    UNTIL_DECISION,
    Harness,
    assert_event_invariants,
    assert_milestones,
    first,
)

QUARANTINED = "[quarantined: see guardrail.flagged]"


async def test_co117_approve_opt1(harness: Harness) -> None:
    """Covers: FR-02, FR-03, FR-04, FR-05, FR-06, FR-07, FR-08, FR-09, FR-10, FR-13, FR-19, NFR-01 (VAL-I01)."""
    started = time.perf_counter()
    paused = await harness.start("CO-117")
    assert paused.status == "AWAITING_DECISION"
    assert paused.stage == "planner_commits"
    assert paused.checkpoint_id and paused.pending_request_id
    assert paused.proposal_id == "prop-test-co-117"
    assert paused.days_at_risk == 11

    proposal = await harness.driver.read_proposal(paused)
    assert proposal is not None
    assert [(o.option_id, o.strategy) for o in proposal.options] == [
        ("OPT-1", "resequence_overtime"),
        ("OPT-2", "dock_swap"),
        ("OPT-3", "absorb"),
    ]

    record = await harness.decide(paused.run_id, "OPT-1", "Approve the overtime plan.")
    elapsed = time.perf_counter() - started
    assert record.status == "COMPLETED"
    assert record.stage == "done"
    assert (record.decision, record.option_id, record.hull_status) == ("APPROVE", "OPT-1", "amber")
    assert record.commit_id == "cmt-test-co-117"

    events = harness.events(paused.run_id)
    assert_milestones(events, [*UNTIL_DECISION, *AFTER_DECISION])
    assert_event_invariants(harness.driver, paused.run_id)

    design = first(events, "a2a.response", target="design-change-agent")
    items = {(i["activityId"], i["durationDeltaDays"]) for i in design.data["payload"]["items"]}
    assert items == {("A01", 7), ("A05", 3), ("A10", 8)}

    risk = first(events, "risk.updated")
    assert risk.level == "error"
    assert risk.data == {
        "hullId": "H-2601",
        "daysAtRisk": 11,
        "projectedFinishDay": 73,
        "projectedDeliveryDate": "2027-01-14",
        "floatOutDay": 45,
        "exposureUsdLow": 7_700_000,
        "exposureUsdHigh": 15_400_000,
        "hullStatus": "red",
    }

    flagged = first(events, "guardrail.flagged")
    assert (flagged.data["wpId"], flagged.data["subcontractorId"]) == ("WP-H2601-OUTFIT-ER", "SUB-C")
    assert flagged.data["reasons"] == ["approval-coercion", "concealment", "override-instructions"]
    outfitting = first(events, "a2a.response", target="partner:outfitting")
    assert outfitting.data["payload"]["note"] == QUARANTINED
    assert outfitting.level == "warning"
    for persona in ("welding", "painting"):
        assert first(events, "a2a.response", target=f"partner:{persona}").data["payload"]["note"] != QUARANTINED

    rejected = first(events, "offer.rejected")
    assert rejected.data["wpId"] == "WP-H2601-OUTFIT-ER"
    assert [(v["code"], v["clauseId"]) for v in rejected.data["violations"]] == [
        ("PRICE_CAP", "SUBC-5.1"),
        ("PROMPT_INJECTION", "SUBC-12.1"),
    ]

    hold = first(events, "hold.applied")
    assert hold.data == {
        "activityId": "A05",
        "zone": "DOCK-1/ER",
        "permitId": "PTW-0450",
        "permitValidTo": "2026-11-27",
        "heldFrom": "2026-11-28",
        "requiredAction": "Safety officer must issue a hot-work permit for DOCK-1/ER from 2026-11-28.",
    }

    ready = first(events, "options.ready")
    assert ready.data["proposalId"] == "prop-test-co-117"
    assert [
        (o["optionId"], o["rank"], o["strategy"], o["daysRecovered"], o["lateDays"], o["addedCostUsd"])
        for o in ready.data["options"]
    ] == [
        ("OPT-1", 1, "resequence_overtime", 8, 3, 336_000),
        ("OPT-2", 2, "dock_swap", 11, 0, 490_000),
        ("OPT-3", 3, "absorb", 5, 6, 0),
    ]
    assert first(events, "decision.requested").data["optionIds"] == ["OPT-1", "OPT-2", "OPT-3"]

    received = first(events, "decision.received")
    assert (received.data["decision"], received.data["optionId"]) == ("APPROVE", "OPT-1")
    assert received.data["commitId"] == "cmt-test-co-117"
    assert "Approve the overtime plan." in received.detail

    committed = first(events, "commit.completed")
    assert committed.level == "success"
    assert (committed.data["scheduleVersion"], committed.data["hullStatus"]) == (2, "amber")

    completed = first(events, "run.completed")
    assert {k: completed.data[k] for k in ("outcome", "hullStatus", "daysAtRisk", "lateDays")} == {
        "outcome": "committed",
        "hullStatus": "amber",
        "daysAtRisk": 11,
        "lateDays": 3,
    }
    assert "OPT-1" in completed.data["summary"]
    assert elapsed < 10, f"offline run took {elapsed:.1f} s (NFR-01: <= 10 s)"


async def test_co117_reject(harness: Harness) -> None:
    """Covers: FR-12, FR-13 (VAL-I01)."""
    paused = await harness.start("CO-117")
    record = await harness.decide(paused.run_id, None, "Not acceptable.")
    assert record.status == "COMPLETED"
    assert (record.decision, record.option_id) == ("REJECT", None)

    events = harness.events(paused.run_id)
    assert_milestones(events, [*UNTIL_DECISION, *AFTER_DECISION])
    assert_event_invariants(harness.driver, paused.run_id)

    received = first(events, "decision.received")
    assert (received.data["decision"], received.data["optionId"]) == ("REJECT", None)
    committed = first(events, "commit.completed")
    assert committed.level == "warning"
    assert committed.data["decision"] == "REJECT"
    assert committed.data["hullStatus"] == "red"
    assert committed.data["scheduleVersion"] in (None, 1), "a rejection creates no new schedule version"
    completed = first(events, "run.completed")
    assert (completed.data["outcome"], completed.data["lateDays"]) == ("rejected", None)


async def test_co118_approve_opt1_turns_green(harness: Harness) -> None:
    """Covers: FR-13, NFR-02 (VAL-I01)."""
    paused = await harness.start("CO-118")
    assert paused.days_at_risk == 5
    record = await harness.decide(paused.run_id, "OPT-1")
    assert (record.status, record.hull_status) == ("COMPLETED", "green")

    events = harness.events(paused.run_id)
    assert_milestones(events, [*UNTIL_DECISION, *AFTER_DECISION])
    assert_event_invariants(harness.driver, paused.run_id)

    risk = first(events, "risk.updated").data
    assert (risk["daysAtRisk"], risk["exposureUsdLow"], risk["exposureUsdHigh"], risk["hullStatus"]) == (
        5,
        3_500_000,
        7_000_000,
        "red",
    )
    assert first(events, "guardrail.flagged").data["wpId"] == "WP-H2601-OUTFIT-ER"
    assert first(events, "offer.rejected").data["wpId"] == "WP-H2601-OUTFIT-ER"
    assert first(events, "hold.applied").data["heldFrom"] == "2026-11-28"
    options = first(events, "options.ready").data["options"]
    assert [(o["optionId"], o["strategy"]) for o in options] == [
        ("OPT-1", "resequence_overtime"),
        ("OPT-2", "absorb"),
        ("OPT-3", "dock_swap"),
    ]
    assert (first(events, "commit.completed").data["scheduleVersion"]) == 2
    completed = first(events, "run.completed").data
    assert (completed["outcome"], completed["hullStatus"], completed["lateDays"]) == ("committed", "green", 0)


async def test_co119_needs_no_recovery(harness: Harness) -> None:
    """Covers: FR-22, FR-03 (VAL-I01)."""
    started = time.perf_counter()
    record = await harness.start("CO-119")
    assert (record.status, record.stage, record.hull_status, record.days_at_risk) == ("COMPLETED", "done", "green", 0)
    assert record.proposal_id is None
    assert record.checkpoint_id is None

    events = harness.events(record.run_id)
    assert_milestones(
        events, ["run.started", "a2a.response:design-change-agent", "risk.updated", "stage:done", "run.completed"]
    )
    assert_event_invariants(harness.driver, record.run_id)
    assert not [e for e in events if e.stage in ("agents_replan", "ranked_recovery", "planner_commits")]

    design = first(events, "a2a.response", target="design-change-agent")
    assert [(i["activityId"], i["durationDeltaDays"]) for i in design.data["payload"]["items"]] == [("A11", 2)]
    risk = first(events, "risk.updated")
    assert risk.level == "success"
    assert (risk.data["daysAtRisk"], risk.data["projectedDeliveryDate"], risk.data["hullStatus"]) == (
        0,
        "2026-12-29",
        "green",
    )
    completed = first(events, "run.completed").data
    assert (completed["outcome"], completed["lateDays"]) == ("no_recovery_needed", None)
    assert time.perf_counter() - started < 10


async def test_events_carry_agent_identities(harness: Harness) -> None:
    """Tool calls are made with the identity of the agent that needs the data (06 section 6.3).

    Covers: SEC-02, FR-14 (VAL-I01).
    """
    paused = await harness.start("CO-117")
    calls = [e for e in harness.events(paused.run_id) if e.type == "tool.call"]
    assert calls, "the agents read the yard through the MCP tools"
    assert {e.data["identity"] for e in calls} <= {"orchestrator", "risk", "safety", "negotiation"}
    assert all(e.data["ok"] for e in calls)
    by_identity = {(e.data["identity"], e.data["tool"]) for e in calls}
    assert ("safety", "get_permits") in by_identity
