"""Commit algorithm, reset and permit issue of the Commit API (Specification/06-interfaces.md section 7)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Callable, Sequence

import pytest
from commit_api.ledger import Ledger, LedgerConflict, SqliteLedger, canonical_json
from commit_api.service import CommitError, CommitService, build_service, commit_id_for
from shipyard_common.auth import Principal
from shipyard_common.config import Settings
from shipyard_common.contracts import CommitRequest, LedgerRow, PermitIssueRequest, Proposal
from shipyard_common.store import LocalJsonStore, load_seed

RUN_ID = "run-20261109-093000-ab12"  # default run of the make_proposal fixture
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
ORCHESTRATOR_ID = "0f0f0f0f-1111-2222-3333-444444444444"


def approve(
    option_id: str | None = "OPT-1", run_id: str = RUN_ID, comment: str = "Approved in the demo"
) -> CommitRequest:
    return CommitRequest(
        run_id=run_id,
        proposal_id="prop-" + run_id.removeprefix("run-"),
        option_id=option_id,
        decision="APPROVE",
        comment=comment,
    )


def reject(run_id: str = RUN_ID) -> CommitRequest:
    return CommitRequest(
        run_id=run_id, proposal_id="prop-" + run_id.removeprefix("run-"), decision="REJECT", comment="Too expensive"
    )


def hull(store: LocalJsonStore) -> dict:
    return store.get("hulls", "H-2601", "H-2601")


def activities(store: LocalJsonStore) -> dict[str, tuple[int, int]]:
    return {
        a["activityId"]: (a["plannedStartDay"], a["plannedFinishDay"])
        for a in store.list("activities", {"hullId": "H-2601"})
    }


def test_approve_opt1_commits_schedule_version_2(
    service: CommitService, local_store: LocalJsonStore, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12, DATA-03 (VAL-U10)."""
    proposal = make_proposal("CO-117")
    option = proposal.options[0]
    assert (option.option_id, option.strategy, option.days_recovered, option.late_days, option.added_cost_usd) == (
        "OPT-1",
        "resequence_overtime",
        8,
        3,
        336000,
    )

    response = service.commit(approve(), planner, trace_id=TRACE_ID)

    assert response.commit_id == "cmt-20261109-093000-ab12" == commit_id_for(RUN_ID)
    assert (response.decision, response.option_id, response.schedule_version) == ("APPROVE", "OPT-1", 2)
    assert response.hull_status == "amber"
    assert response.idempotent_replay is False
    assert [row.entry_type for row in response.ledger] == ["PROPOSAL", "APPROVAL", "COMMIT"]

    # Cosmos DB side (step 7): activities, schedule version, hull and proposal.
    assert activities(local_store) == {s.activity_id: (s.start_day, s.finish_day) for s in option.schedule}
    version = local_store.get("scheduleVersions", "H-2601-v2", "H-2601")
    assert version["version"] == 2
    assert version["createdBy"] == "Pat Planner"
    assert (version["runId"], version["proposalId"], version["optionId"]) == (RUN_ID, proposal.proposal_id, "OPT-1")
    assert version["reason"].startswith("CO-117 recovery: OPT-1")
    assert [a["activityId"] for a in version["activities"]] == sorted(s.activity_id for s in option.schedule)
    overtime = {s.activity_id: s.overtime_days for s in option.schedule}
    assert {a["activityId"]: a["overtimeDays"] for a in version["activities"]} == overtime
    assert sum(overtime.values()) > 0
    assert (hull(local_store)["currentScheduleVersion"], hull(local_store)["status"]) == (2, "amber")
    assert local_store.get("proposals", proposal.proposal_id, RUN_ID)["status"] == "COMMITTED"
    assert len(local_store.list("scheduleVersions", {"hullId": "H-2601"})) == 2


def test_ledger_rows_carry_payload_hashes_actors_and_ledger_metadata(
    service: CommitService, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: DATA-03, FR-12, FR-15 (VAL-U10)."""
    proposal = make_proposal("CO-117")
    option = proposal.options[0]

    rows = service.commit(approve(), planner, trace_id=TRACE_ID).ledger

    for row in rows:
        assert row.payload_hash == hashlib.sha256(row.payload.encode("utf-8")).hexdigest()
        assert row.payload == json.dumps(json.loads(row.payload), sort_keys=True, separators=(",", ":"))
        assert (row.run_id, row.hull_id, row.change_order_id) == (RUN_ID, "H-2601", "CO-117")
        assert (row.proposal_id, row.option_id, row.trace_id) == (proposal.proposal_id, "OPT-1", TRACE_ID)
        assert row.entry_id is not None and row.created_at_utc is not None
    assert {row.ledger_transaction_id for row in rows} == {1}
    assert [row.ledger_sequence_number for row in rows] == [0, 1, 2]

    proposal_row, approval_row, commit_row = rows
    assert (proposal_row.actor_type, proposal_row.actor_id, proposal_row.actor_name) == (
        "agent",
        ORCHESTRATOR_ID,
        "orchestrator",
    )
    for row in (approval_row, commit_row):
        assert (row.actor_type, row.actor_id, row.actor_name) == ("user", planner.object_id, "Pat Planner")

    assert json.loads(proposal_row.payload) == {
        "proposalId": proposal.proposal_id,
        "runId": RUN_ID,
        "hullId": "H-2601",
        "changeOrderId": "CO-117",
        "daysAtRisk": 11,
        "baseScheduleVersion": 1,
        "optionIds": ["OPT-1", "OPT-2", "OPT-3"],
        "selectedOption": {
            "optionId": "OPT-1",
            "rank": 1,
            "strategy": "resequence_overtime",
            "daysRecovered": 8,
            "lateDays": 3,
            "addedCostUsd": 336000,
            "dockAdherence": option.dock_adherence,
            "dockBookingsChanged": option.dock_bookings_changed,
            "scoreUsd": option.score_usd,
            "projectedDeliveryDate": option.projected_delivery_date.isoformat(),
        },
    }
    assert json.loads(approval_row.payload) == {
        "decision": "APPROVE",
        "optionId": "OPT-1",
        "comment": "Approved in the demo",
        "approver": {"oid": planner.object_id, "name": "Pat Planner"},
    }
    commit_payload = json.loads(commit_row.payload)
    assert commit_payload == {
        "commitId": "cmt-20261109-093000-ab12",
        "previousScheduleVersion": 1,
        "scheduleVersion": 2,
        "hullStatus": "amber",
        "projectedDeliveryDate": option.projected_delivery_date.isoformat(),
        "changes": [change.dump() for change in option.changes],
    }
    assert len(commit_payload["changes"]) == 11
    assert commit_row.payload_hash == hashlib.sha256(canonical_json(commit_payload).encode()).hexdigest()

    assert service.ledger_rows(RUN_ID).rows == rows


def test_proposal_actor_defaults_to_orchestrator_without_client_id(
    local_store: LocalJsonStore,
    ledger: SqliteLedger,
    settings: Settings,
    planner: Principal,
    make_proposal: Callable[..., Proposal],
) -> None:
    """Covers: DATA-03 (VAL-U10)."""
    make_proposal("CO-117")
    plain = dataclasses.replace(settings, agent_client_ids={})

    rows = CommitService(local_store, ledger, plain).commit(approve(), planner).ledger

    assert (rows[0].actor_type, rows[0].actor_id, rows[0].actor_name) == ("agent", "orchestrator", "orchestrator")


def test_replay_is_idempotent(
    service: CommitService, local_store: LocalJsonStore, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    make_proposal("CO-117")
    first = service.commit(approve(), planner, trace_id=TRACE_ID)
    state = {name: local_store.list(name) for name in ("activities", "scheduleVersions", "hulls", "proposals")}

    second = service.commit(approve(comment="clicked twice"), planner)

    assert second.idempotent_replay is True
    assert (second.commit_id, second.schedule_version, second.hull_status) == (first.commit_id, 2, "amber")
    assert second.ledger == first.ledger
    assert service.ledger_rows(RUN_ID).rows == first.ledger
    assert {name: local_store.list(name) for name in state} == state


def test_replay_reapplies_a_decision_whose_cosmos_update_failed(
    service: CommitService,
    local_store: LocalJsonStore,
    planner: Principal,
    make_proposal: Callable[..., Proposal],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    proposal = make_proposal("CO-117")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Cosmos DB unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_apply_approval", fail)
        with pytest.raises(RuntimeError):
            service.commit(approve(), planner, trace_id=TRACE_ID)
    assert len(service.ledger_rows(RUN_ID).rows) == 3
    assert hull(local_store)["currentScheduleVersion"] == 1
    assert local_store.get("proposals", proposal.proposal_id, RUN_ID)["status"] == "PENDING_DECISION"

    replay = service.commit(approve(), planner)

    assert replay.idempotent_replay is True
    assert (replay.schedule_version, replay.hull_status) == (2, "amber")
    assert (hull(local_store)["currentScheduleVersion"], hull(local_store)["status"]) == (2, "amber")
    version = local_store.get("scheduleVersions", "H-2601-v2", "H-2601")
    assert version["createdBy"] == "Pat Planner"
    assert version["createdAt"].startswith(replay.ledger[2].created_at_utc.strftime("%Y-%m-%dT%H:%M:%S"))
    assert activities(local_store) == {s.activity_id: (s.start_day, s.finish_day) for s in proposal.options[0].schedule}
    assert local_store.get("proposals", proposal.proposal_id, RUN_ID)["status"] == "COMMITTED"


class RacingLedger:
    """Lets a concurrent call win the ledger insert just before this call inserts its own rows."""

    kind = "sqlite"

    def __init__(self, inner: Ledger, winner: Callable[[], object]) -> None:
        self.inner = inner
        self.winner = winner
        self.raced = False

    def rows(self, run_id: str) -> list[LedgerRow]:
        return self.inner.rows(run_id)

    def insert(self, rows: Sequence[LedgerRow]) -> None:
        if not self.raced:
            self.raced = True
            self.winner()
        self.inner.insert(rows)


def test_concurrent_winner_with_the_same_decision_becomes_a_replay(
    local_store: LocalJsonStore,
    ledger: SqliteLedger,
    settings: Settings,
    planner: Principal,
    make_proposal: Callable[..., Proposal],
) -> None:
    """Covers: FR-12, DATA-03 (VAL-U10)."""
    make_proposal("CO-117")
    winner = CommitService(local_store, ledger, settings)
    racing = CommitService(local_store, RacingLedger(ledger, lambda: winner.commit(approve(), planner)), settings)

    response = racing.commit(approve(), planner)

    assert response.idempotent_replay is True
    assert (response.schedule_version, response.hull_status) == (2, "amber")
    assert [row.entry_type for row in ledger.rows(RUN_ID)] == ["PROPOSAL", "APPROVAL", "COMMIT"]


def test_concurrent_winner_with_another_decision_is_a_conflict(
    local_store: LocalJsonStore,
    ledger: SqliteLedger,
    settings: Settings,
    planner: Principal,
    make_proposal: Callable[..., Proposal],
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    make_proposal("CO-117")
    winner = CommitService(local_store, ledger, settings)
    racing = CommitService(local_store, RacingLedger(ledger, lambda: winner.commit(reject(), planner)), settings)

    with pytest.raises(CommitError) as error:
        racing.commit(approve(), planner)

    assert (error.value.status, error.value.code) == (409, "DECISION_CONFLICT")
    assert [row.entry_type for row in ledger.rows(RUN_ID)] == ["PROPOSAL", "REJECTION"]


@pytest.mark.parametrize("second", [reject(), approve("OPT-2"), approve(None)], ids=["reject", "other-option", "none"])
def test_a_different_decision_for_the_run_is_a_conflict(
    second: CommitRequest, service: CommitService, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    make_proposal("CO-117")
    service.commit(approve(), planner)

    with pytest.raises(CommitError) as error:
        service.commit(second, planner)

    assert (error.value.status, error.value.code) == (409, "DECISION_CONFLICT")
    assert len(service.ledger_rows(RUN_ID).rows) == 3


@pytest.mark.parametrize("option_id", ["OPT-9", None])
def test_unknown_or_missing_option_is_rejected(
    option_id: str | None,
    service: CommitService,
    local_store: LocalJsonStore,
    planner: Principal,
    make_proposal: Callable[..., Proposal],
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    make_proposal("CO-117")

    with pytest.raises(CommitError) as error:
        service.commit(approve(option_id), planner)

    assert (error.value.status, error.value.code) == (400, "UNKNOWN_OPTION")
    assert service.ledger_rows(RUN_ID).rows == []
    assert hull(local_store)["currentScheduleVersion"] == 1


def test_stale_proposal_is_rejected(
    service: CommitService, local_store: LocalJsonStore, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    other_run = "run-20261109-100000-cd34"
    make_proposal("CO-117")
    make_proposal("CO-118", run_id=other_run)
    service.commit(approve(), planner)

    with pytest.raises(CommitError) as error:
        service.commit(approve(run_id=other_run), planner)

    assert (error.value.status, error.value.code) == (409, "STALE_PROPOSAL")
    assert error.value.message == "Hull H-2601 is at schedule version 2; the proposal was built on version 1."
    assert service.ledger_rows(other_run).rows == []
    assert hull(local_store)["currentScheduleVersion"] == 2


def test_unknown_proposal_or_run_is_not_found(
    service: CommitService, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12 (VAL-U10)."""
    make_proposal("CO-117")
    wrong_run = approve().model_copy(update={"run_id": "run-20261109-100000-cd34"})

    for request in (approve(run_id="run-20261109-100000-cd34"), wrong_run):
        with pytest.raises(CommitError) as error:
            service.commit(request, planner)
        assert (error.value.status, error.value.code) == (404, "NOT_FOUND")


def test_rejection_turns_the_hull_red_and_keeps_the_schedule(
    service: CommitService, local_store: LocalJsonStore, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12, FR-13, DATA-03 (VAL-U10)."""
    proposal = make_proposal("CO-117")
    before = activities(local_store)

    response = service.commit(reject(), planner, trace_id=TRACE_ID)

    assert (response.decision, response.option_id, response.schedule_version) == ("REJECT", None, None)
    assert response.hull_status == "red"
    assert [row.entry_type for row in response.ledger] == ["PROPOSAL", "REJECTION"]
    proposal_row, rejection_row = response.ledger
    assert proposal_row.option_id is None
    assert json.loads(proposal_row.payload)["selectedOption"] is None
    assert json.loads(proposal_row.payload)["optionIds"] == ["OPT-1", "OPT-2", "OPT-3"]
    assert json.loads(rejection_row.payload) == {
        "decision": "REJECT",
        "optionId": None,
        "comment": "Too expensive",
        "approver": {"oid": planner.object_id, "name": "Pat Planner"},
    }
    assert (rejection_row.actor_type, rejection_row.actor_id) == ("user", planner.object_id)
    assert (hull(local_store)["status"], hull(local_store)["currentScheduleVersion"]) == ("red", 1)
    assert activities(local_store) == before
    assert local_store.get("scheduleVersions", "H-2601-v2", "H-2601") is None
    assert local_store.get("proposals", proposal.proposal_id, RUN_ID)["status"] == "REJECTED"

    replay = service.commit(reject(), planner)
    assert replay.idempotent_replay is True
    assert (replay.hull_status, replay.ledger) == ("red", response.ledger)


def test_co118_approval_turns_the_hull_green(
    service: CommitService, local_store: LocalJsonStore, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-12, FR-13 (VAL-U10)."""
    proposal = make_proposal("CO-118")
    option = proposal.options[0]
    assert proposal.days_at_risk == 5
    assert (option.strategy, option.days_recovered, option.late_days, option.added_cost_usd) == (
        "resequence_overtime",
        5,
        0,
        96000,
    )

    response = service.commit(approve(), planner)

    assert (response.schedule_version, response.hull_status) == (2, "green")
    assert (hull(local_store)["currentScheduleVersion"], hull(local_store)["status"]) == (2, "green")


def test_reset_restores_operational_containers_and_keeps_proposals_and_ledger(
    service: CommitService, local_store: LocalJsonStore, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: FR-16, DATA-02 (VAL-U11)."""
    proposal = make_proposal("CO-117")
    rows = service.commit(approve(), planner).ledger
    local_store.upsert("runs", {"id": RUN_ID, "runId": RUN_ID, "docType": "run"})

    response = service.reset(planner)

    seed = service.settings.seed_dir
    assert response.containers["scheduleVersions"] == len(load_seed(seed, "scheduleVersions"))
    assert response.containers["activities"] == len(load_seed(seed, "activities"))
    assert response.reset_by == "Pat Planner"
    assert response.reset_at.tzinfo is not None
    assert (hull(local_store)["currentScheduleVersion"], hull(local_store)["status"]) == (1, "green")
    assert local_store.list("scheduleVersions") == load_seed(seed, "scheduleVersions")
    assert local_store.list("activities") == load_seed(seed, "activities")
    assert local_store.get("proposals", proposal.proposal_id, RUN_ID)["status"] == "COMMITTED"
    assert local_store.get("runs", RUN_ID, RUN_ID) is not None
    assert service.ledger_rows(RUN_ID).rows == rows

    # A replay after the reset returns the stored result without re-applying it.
    replay = service.commit(approve(), planner)
    assert replay.idempotent_replay is True
    assert hull(local_store)["currentScheduleVersion"] == 1


def test_issue_permit_uses_the_next_free_number(
    service: CommitService, local_store: LocalJsonStore, safety_officer: Principal
) -> None:
    """Covers: FR-17, SEC-04 (VAL-U09)."""
    request = PermitIssueRequest(
        zone="dock-1/er", valid_from="2026-12-14", valid_to="2026-12-31", run_id="run-20261109-093000-ab12"
    )

    first = service.issue_permit(request, safety_officer)
    second = service.issue_permit(request.model_copy(update={"permit_type": "CONFINED_SPACE"}), safety_officer)

    assert (first.permit_id, first.id, second.permit_id) == ("PTW-0454", "PTW-0454", "PTW-0455")
    assert (first.zone, first.permit_type, first.status, first.issued_by) == (
        "DOCK-1/ER",
        "HOT_WORK",
        "ACTIVE",
        "Sam Safety",
    )
    assert second.permit_type == "CONFINED_SPACE"
    stored = local_store.get("permits", "PTW-0454", "DOCK-1/ER")
    assert stored["validFrom"] == "2026-12-14" and stored["validTo"] == "2026-12-31"
    assert stored["runId"] == RUN_ID
    assert first.dump() == {k: v for k, v in stored.items() if k != "runId"}


def test_issue_permit_validates_dates_and_zone(service: CommitService, safety_officer: Principal) -> None:
    """Covers: FR-17, SEC-04 (VAL-U09)."""
    for request in (
        PermitIssueRequest(zone="DOCK-1/ER", valid_from="2026-12-14", valid_to="2026-12-13"),
        PermitIssueRequest(zone="DOCK-9/XYZ", valid_from="2026-12-14", valid_to="2026-12-20"),
    ):
        with pytest.raises(CommitError) as error:
            service.issue_permit(request, safety_officer)
        assert (error.value.status, error.value.code) == (400, "INVALID_REQUEST")
        assert error.value.details
    assert (
        service.issue_permit(
            PermitIssueRequest(zone="SHOP-2", valid_from="2026-12-14", valid_to="2026-12-14"), safety_officer
        ).zone
        == "SHOP-2"
    )


def test_ledger_rows_of_an_unknown_run_are_empty_and_malformed_ids_are_rejected(service: CommitService) -> None:
    """Covers: FR-15 (VAL-C03)."""
    assert service.ledger_rows("run-20990101-000000-ffff").rows == []
    with pytest.raises(CommitError) as error:
        service.ledger_rows("not-a-run")
    assert (error.value.status, error.value.code) == (400, "INVALID_REQUEST")


def test_build_service_uses_local_backends(settings: Settings) -> None:
    """Covers: NFR-07 (VAL-I03)."""
    built = build_service(settings)

    assert isinstance(built.store, LocalJsonStore)
    assert isinstance(built.ledger, SqliteLedger)
    assert built.ledger.path == settings.local_state_dir / "ledger.db"
    assert built.health() == {"status": "ok", "store": "local", "ledger": "sqlite"}


def test_ledger_conflict_without_rows_is_not_swallowed(
    local_store: LocalJsonStore, settings: Settings, planner: Principal, make_proposal: Callable[..., Proposal]
) -> None:
    """Covers: DATA-03 (VAL-U10)."""

    class BrokenLedger:
        kind = "sqlite"

        def rows(self, run_id: str) -> list[LedgerRow]:
            return []

        def insert(self, rows: Sequence[LedgerRow]) -> None:
            raise LedgerConflict("unique violation")

    make_proposal("CO-117")
    with pytest.raises(LedgerConflict):
        CommitService(local_store, BrokenLedger(), settings).commit(approve(), planner)
    assert hull(local_store)["currentScheduleVersion"] == 1
