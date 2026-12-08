"""Fixtures for the Commit API tests: tmp local state, a tmp SQLite ledger and golden proposals (05 section 8)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from commit_api.ledger import SqliteLedger
from commit_api.service import CommitService
from shipyard_common import impact, offers, partners, planning, safety, screening, solver_core, store
from shipyard_common.auth import Principal
from shipyard_common.config import Settings, get_settings
from shipyard_common.contracts import NegotiationOutcome, Proposal, RankedOption
from shipyard_common.store import LocalJsonStore

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
RUN_ID = "run-20261109-093000-ab12"
PROPOSAL_CREATED_AT = datetime(2026, 11, 9, 9, 31, tzinfo=UTC)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def golden_plan(change_order_id: str) -> tuple[planning.PlanningData, int, tuple[RankedOption, ...]]:
    """The deterministic planning pipeline on the seed: impact -> projection -> partners -> safety -> solver -> rank."""
    docs = {name: store.load_seed(DATA_DIR / "seed", name) for name in store.PLANNING_CONTAINERS}
    data = planning.PlanningData.from_documents(docs, "H-2601")
    enclave = DATA_DIR / "enclave"
    change_order = _read(enclave / "change-orders" / f"{change_order_id}.json")
    extracts = [_read(enclave / ref) for ref in change_order["designExtracts"]]
    delta = impact.derive_delta(change_order, extracts, _read(enclave / "work-type-map.json"))
    projection = planning.project(data, delta)
    outcomes, terms = [], []
    for wp in planning.affected_work_packages(data, projection):
        request = planning.negotiation_request(data, wp, projection)
        offer = partners.reply(data.subcontractors[wp.subcontractor_id].partner_key, request)
        screen = screening.heuristic_screen(offer.note)
        check = offers.check_offer(data.contracts[wp.contract_id], wp, request, offer, data.hull.status_date, screen)
        outcome = NegotiationOutcome(
            wp_id=wp.wp_id,
            activity_id=wp.activity_id,
            subcontractor_id=wp.subcontractor_id,
            request=request,
            offer=offer,
            check=check,
            screening=screen,
            outcome=offers.outcome_for(offer, check),
        )
        outcomes.append(outcome)
        terms.append(offers.partner_terms(outcome, data.plan_start))
    assessment = safety.assess(data.activities, projection, data.permits, data.welders, data.plan_start)
    response = solver_core.solve(planning.solver_request(data, delta, projection, assessment, terms, RUN_ID))
    options = planning.rank_and_build_options(data, response, delta, assessment, outcomes)
    return data, projection.late_days, tuple(options)


def golden_proposal(change_order_id: str, run_id: str) -> Proposal:
    data, days_at_risk, options = golden_plan(change_order_id)
    return planning.build_proposal(
        data, run_id, change_order_id, days_at_risk, list(options), trace_id=None, created_at=PROPOSAL_CREATED_AT
    )


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    """Local backends in a tmp state folder; ``get_settings()`` sees the same values."""
    state = tmp_path / "state"
    monkeypatch.setenv("DATA_BACKEND", "local")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("LOCAL_STATE_DIR", str(state))
    monkeypatch.setenv("SHIPYARD_DATA_DIR", str(DATA_DIR))
    monkeypatch.setenv("ORCHESTRATOR_CLIENT_ID", "0f0f0f0f-1111-2222-3333-444444444444")
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
def local_store(settings: Settings) -> LocalJsonStore:
    return LocalJsonStore(settings.local_state_dir, settings.seed_dir)


@pytest.fixture
def ledger(settings: Settings) -> SqliteLedger:
    return SqliteLedger(settings.ledger_db_path)


@pytest.fixture
def service(local_store: LocalJsonStore, ledger: SqliteLedger, settings: Settings) -> CommitService:
    return CommitService(local_store, ledger, settings)


@pytest.fixture
def planner() -> Principal:
    return Principal(
        object_id="7d1c6a52-0000-4000-8000-00000000a001",
        name="Pat Planner",
        tenant_id="11111111-1111-1111-1111-111111111111",
        client_id="ui-client",
        delegated=True,
        scopes=frozenset({"Schedule.Commit"}),
        roles=frozenset({"Planner"}),
    )


@pytest.fixture
def safety_officer() -> Principal:
    return Principal(
        object_id="7d1c6a52-0000-4000-8000-00000000a002",
        name="Sam Safety",
        tenant_id="11111111-1111-1111-1111-111111111111",
        client_id="ui-client",
        delegated=True,
        scopes=frozenset({"Permit.Issue"}),
        roles=frozenset({"SafetyOfficer"}),
    )


@pytest.fixture
def make_proposal(local_store: LocalJsonStore) -> Callable[..., Proposal]:
    """Builds a golden proposal and stores it in ``proposals`` (as the Orchestrator does, FR-10)."""

    def make(change_order_id: str = "CO-117", run_id: str = RUN_ID, **updates: Any) -> Proposal:
        proposal = golden_proposal(change_order_id, run_id)
        if updates:
            proposal = proposal.model_copy(update=updates)
        local_store.upsert("proposals", proposal.dump())
        return proposal

    return make
