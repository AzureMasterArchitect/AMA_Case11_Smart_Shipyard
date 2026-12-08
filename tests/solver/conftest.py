"""Fixtures for the constraint solver service tests: golden solver requests built like the scenario (05 §8)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from shipyard_common import impact, offers, partners, planning, safety, screening, store
from shipyard_common.config import get_settings
from shipyard_common.contracts import NegotiationOutcome, SolverRequest

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def _golden_request(change_order_id: str) -> SolverRequest:
    """impact -> projection -> safety -> scripted partners + offer checks -> partner terms -> SolverRequest."""
    docs = {name: store.load_seed(DATA_DIR / "seed", name) for name in store.PLANNING_CONTAINERS}
    data = planning.PlanningData.from_documents(docs)
    enclave = DATA_DIR / "enclave"
    change_order = _read(enclave / "change-orders" / f"{change_order_id}.json")
    extracts = [_read(enclave / ref) for ref in change_order["designExtracts"]]
    delta = impact.derive_delta(change_order, extracts, _read(enclave / "work-type-map.json"))
    projection = planning.project(data, delta)
    assessment = safety.assess(data.activities, projection, data.permits, data.welders, data.plan_start)
    terms = []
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
        terms.append(offers.partner_terms(outcome, data.plan_start))
    return planning.solver_request(data, delta, projection, assessment, terms, f"run-test-{change_order_id.lower()}")


@pytest.fixture
def golden_request() -> Callable[[str], dict[str, Any]]:
    """Returns the camelCase JSON body of the golden ``SolverRequest`` for a change order."""
    return lambda change_order_id: _golden_request(change_order_id).dump()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    get_settings.cache_clear()
    from shipyard_solver.app import create_app

    with TestClient(create_app()) as test_client:
        yield test_client
    get_settings.cache_clear()
