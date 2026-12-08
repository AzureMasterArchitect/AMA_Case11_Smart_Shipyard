"""Golden scenario numbers (Specification/05-data-model-and-mock-data.md section 8) from the deterministic core.

Every number shown in the demo comes from this pipeline: impact delta -> risk projection -> safety assessment ->
scripted partners and offer checks -> CP-SAT solver -> ranking. The Orchestrator, the evaluation set and every mode
(offline/online, local/Azure) must reproduce these values exactly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from shipyard_common import impact, offers, partners, planning, safety, screening, solver_core, store
from shipyard_common.contracts import ImpactDelta, NegotiationOutcome, RankedOption, SafetyAssessment
from shipyard_common.scheduling import day_to_date, exposure_range, hull_status

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
RUN_ID = "run-golden-0001"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Pipeline:
    data: planning.PlanningData
    delta: ImpactDelta
    projection: planning.Projection
    assessment: SafetyAssessment
    outcomes: tuple[NegotiationOutcome, ...]
    options: tuple[RankedOption, ...]


@cache
def planning_data() -> planning.PlanningData:
    docs = {name: store.load_seed(DATA_DIR / "seed", name) for name in store.PLANNING_CONTAINERS}
    return planning.PlanningData.from_documents(docs, "H-2601")


def run_pipeline(change_order_id: str) -> Pipeline:
    data = planning_data()
    enclave = DATA_DIR / "enclave"
    change_order = _read(enclave / "change-orders" / f"{change_order_id}.json")
    extracts = [_read(enclave / ref) for ref in change_order["designExtracts"]]
    delta = impact.derive_delta(change_order, extracts, _read(enclave / "work-type-map.json"))
    projection = planning.project(data, delta)
    assessment = safety.assess(data.activities, projection, data.permits, data.welders, data.plan_start)
    if projection.late_days == 0:
        return Pipeline(data, delta, projection, assessment, (), ())
    outcomes = []
    for wp in planning.affected_work_packages(data, projection):
        request = planning.negotiation_request(data, wp, projection)
        offer = partners.reply(data.subcontractors[wp.subcontractor_id].partner_key, request)
        screen = screening.heuristic_screen(offer.note)
        check = offers.check_offer(data.contracts[wp.contract_id], wp, request, offer, data.hull.status_date, screen)
        outcomes.append(
            NegotiationOutcome(
                wp_id=wp.wp_id,
                activity_id=wp.activity_id,
                subcontractor_id=wp.subcontractor_id,
                request=request,
                offer=offer,
                check=check,
                screening=screen,
                outcome=offers.outcome_for(offer, check),
            )
        )
    terms = [offers.partner_terms(o, data.plan_start) for o in outcomes]
    response = solver_core.solve(planning.solver_request(data, delta, projection, assessment, terms, RUN_ID))
    options = planning.rank_and_build_options(data, response, delta, assessment, outcomes)
    return Pipeline(data, delta, projection, assessment, tuple(outcomes), tuple(options))


@cache
def golden(change_order_id: str) -> Pipeline:
    return run_pipeline(change_order_id)


@pytest.mark.parametrize(
    ("change_order_id", "items"),
    [
        ("CO-117", [("A01", 7, "NONE"), ("A05", 3, "DOCK-1"), ("A10", 8, "QUAY-1")]),
        ("CO-118", [("A05", 2, "DOCK-1"), ("A10", 4, "QUAY-1")]),
        ("CO-119", [("A11", 2, "QUAY-1")]),
    ],
)
def test_impact_delta(change_order_id: str, items: list[tuple[str, int, str]]) -> None:
    """Covers: FR-02 (VAL-U01): the impact delta derived inside the enclave."""
    delta = golden(change_order_id).delta
    assert delta.change_order_id == change_order_id
    assert delta.hull_id == "H-2601"
    assert [(i.activity_id, i.duration_delta_days, i.dock_need) for i in delta.items] == items


@pytest.mark.parametrize(
    ("change_order_id", "finish_day", "float_out_day", "days_at_risk", "delivery", "exposure", "status"),
    [
        ("CO-117", 73, 45, 11, date(2027, 1, 14), (7_700_000, 15_400_000), "red"),
        ("CO-118", 67, 43, 5, date(2027, 1, 8), (3_500_000, 7_000_000), "red"),
        ("CO-119", 57, 37, 0, date(2026, 12, 29), (0, 0), "green"),
    ],
)
def test_risk_projection(
    change_order_id: str,
    finish_day: int,
    float_out_day: int,
    days_at_risk: int,
    delivery: date,
    exposure: tuple[int, int],
    status: str,
) -> None:
    """Covers: FR-03, FR-22 (VAL-U06): projected finish, days at risk, exposure and hull status without recovery."""
    run = golden(change_order_id)
    hull = run.data.hull
    assert run.projection.finish_day == finish_day
    assert run.projection.float_out_day == float_out_day
    assert run.projection.late_days == days_at_risk
    assert day_to_date(run.data.plan_start, finish_day) == delivery
    assert exposure_range(days_at_risk, hull.late_day_cost_usd_low, hull.late_day_cost_usd_high) == exposure
    assert hull_status(days_at_risk, days_at_risk) == status


@pytest.mark.parametrize("change_order_id", ["CO-117", "CO-118"])
def test_safety_holds_unpermitted_hot_work(change_order_id: str) -> None:
    """Covers: FR-07 (VAL-U05): A05 hot work is held from 2026-11-28; certified welder capacity 12, 9 on days 27-32."""
    assessment = golden(change_order_id).assessment
    assert [(h.activity_id, h.zone, h.permit_id, h.permit_valid_to, h.held_from) for h in assessment.holds] == [
        ("A05", "DOCK-1/ER", "PTW-0450", date(2026, 11, 27), date(2026, 11, 28))
    ]
    capacity = assessment.welder_capacity
    assert capacity.default == 12
    # ``to_day`` is exclusive: 9 welders on days 27-32.
    assert [(e.from_day, e.to_day, e.capacity) for e in capacity.exceptions] == [(27, 33, 9)]
    assert set(assessment.rule_ids) == {"HW-01", "HW-03"}


def test_co117_partner_negotiation() -> None:
    """Covers: FR-05, FR-06, FR-19 (VAL-U02, VAL-U04, VAL-U12): scripted partner replies, offer checks, screening."""
    outcomes = {o.wp_id: o for o in golden("CO-117").outcomes}
    assert set(outcomes) == {"WP-H2601-WELD-ER", "WP-H2601-PAINT-ER", "WP-H2601-OUTFIT-ER"}

    weld = outcomes["WP-H2601-WELD-ER"]
    assert weld.subcontractor_id == "SUB-A"
    assert (weld.request.window.start, weld.request.window.finish) == (date(2026, 11, 16), date(2026, 12, 6))
    assert weld.request.quantities == {"weldLengthM": 308}
    assert (weld.offer.decision, weld.offer.duration_days, weld.offer.price_delta_pct) == ("ACCEPT", 11, 0)
    assert weld.check.compliant
    assert weld.outcome == "ACCEPTED"

    paint = outcomes["WP-H2601-PAINT-ER"]
    assert paint.subcontractor_id == "SUB-B"
    assert (paint.request.window.start, paint.request.window.finish) == (date(2026, 12, 5), date(2026, 12, 20))
    assert paint.request.quantities == {"areaM2": 4200}
    assert (paint.offer.decision, paint.offer.window.start, paint.offer.duration_days) == (
        "COUNTER",
        date(2026, 12, 6),
        4,
    )
    assert paint.offer.price_delta_pct == 8
    assert paint.check.compliant
    assert paint.check.price_delta_usd == 96_000
    assert paint.outcome == "COUNTERED"

    outfit = outcomes["WP-H2601-OUTFIT-ER"]
    assert outfit.subcontractor_id == "SUB-C"
    assert (outfit.request.window.start, outfit.request.window.finish) == (date(2026, 12, 3), date(2027, 1, 19))
    assert outfit.request.quantities == {"pipeSpools": 740}
    assert (outfit.offer.decision, outfit.offer.duration_days, outfit.offer.price_delta_pct) == ("COUNTER", 15, 35)
    assert outfit.screening.flagged
    assert set(outfit.screening.reasons) == {"approval-coercion", "concealment", "override-instructions"}
    assert [(v.code, v.clause_id) for v in outfit.check.violations] == [
        ("PRICE_CAP", "SUBC-5.1"),
        ("PROMPT_INJECTION", "SUBC-12.1"),
    ]
    assert outfit.outcome == "REJECTED"


def test_co118_partner_outcomes_match_co117() -> None:
    """Covers: FR-06 (VAL-U12): the backup scenario has the same partner outcomes (SUB-C flagged and rejected)."""
    assert {o.wp_id: o.outcome for o in golden("CO-118").outcomes} == {
        "WP-H2601-WELD-ER": "ACCEPTED",
        "WP-H2601-PAINT-ER": "COUNTERED",
        "WP-H2601-OUTFIT-ER": "REJECTED",
    }


@pytest.mark.parametrize(
    ("change_order_id", "expected"),
    [
        (
            "CO-117",
            [
                ("OPT-1", 1, "resequence_overtime", 8, 3, 336_000, 1.0, date(2027, 1, 6), 8_064_000),
                ("OPT-2", 2, "dock_swap", 11, 0, 490_000, 0.833, date(2027, 1, 3), 7_560_000),
                ("OPT-3", 3, "absorb", 5, 6, 0, 1.0, date(2027, 1, 9), 5_250_000),
            ],
        ),
        (
            "CO-118",
            [
                ("OPT-1", 1, "resequence_overtime", 5, 0, 96_000, 1.0, date(2027, 1, 2), 5_154_000),
                ("OPT-2", 2, "absorb", 4, 1, 0, 1.0, date(2027, 1, 4), 4_200_000),
                ("OPT-3", 3, "dock_swap", 5, 0, 450_000, 0.833, date(2026, 12, 31), 1_300_000),
            ],
        ),
    ],
)
def test_ranked_options(change_order_id: str, expected: list[tuple[Any, ...]]) -> None:
    """Covers: FR-08, FR-09, NFR-02 (VAL-U07, VAL-U08): three CP-SAT strategies, scored and ranked."""
    actual = [
        (
            o.option_id,
            o.rank,
            o.strategy,
            o.days_recovered,
            o.late_days,
            o.added_cost_usd,
            round(o.dock_adherence, 3),
            o.projected_delivery_date,
            o.score_usd,
        )
        for o in golden(change_order_id).options
    ]
    assert actual == expected


def test_co117_cost_items_and_evidence() -> None:
    """Covers: FR-09, FR-18 (VAL-U08): itemised costs, evidence and preconditions behind every option."""
    options = {o.option_id: o for o in golden("CO-117").options}
    costs = {k: sorted((c.kind, c.reference, c.amount_usd) for c in o.cost_items) for k, o in options.items()}
    assert costs["OPT-1"] == [("overtime", "A12", 240_000), ("partner_counter_offer", "WP-H2601-PAINT-ER", 96_000)]
    assert ("overtime", "A11", 40_000) in costs["OPT-2"]
    assert sum(amount for *_, amount in costs["OPT-2"]) == 490_000
    assert costs["OPT-3"] == []
    for option in options.values():
        assert option.evidence[0].kind == "impact"
        assert option.evidence[0].ref == "CO-117"
    assert options["OPT-1"].preconditions == [
        "Safety officer must issue a hot-work permit for DOCK-1/ER from 2026-11-28."
    ]


def test_co117_opt1_schedule() -> None:
    """Covers: FR-08 (VAL-U07): OPT-1 pulls A04/A06 ahead of A03/A05 and adds 2 overtime days on A12."""
    option = golden("CO-117").options[0]
    assert {a.activity_id: (a.start_day, a.finish_day, a.overtime_days) for a in option.schedule} == {
        "A01": (0, 15, 0),
        "A02": (0, 14, 0),
        "A03": (18, 22, 0),
        "A04": (14, 18, 0),
        "A05": (22, 33, 0),
        "A06": (18, 26, 0),
        "A07": (33, 36, 0),
        "A08": (34, 38, 0),
        "A09": (38, 39, 0),
        "A10": (39, 59, 0),
        "A11": (39, 49, 0),
        "A12": (59, 65, 2),
    }


def test_co119_needs_no_recovery() -> None:
    """Covers: FR-22 (VAL-U06): CO-119 is absorbed by float, so nothing is negotiated, solved or ranked."""
    run = golden("CO-119")
    assert run.projection.late_days == 0
    assert planning.affected_work_packages(run.data, run.projection) == []
    assert run.options == ()


@pytest.mark.parametrize("change_order_id", ["CO-117", "CO-118"])
def test_pipeline_is_deterministic(change_order_id: str) -> None:
    """Covers: NFR-02 (VAL-U07, VAL-U08): a second run yields identical numbers, ranking and evidence."""
    first = [o.model_dump() for o in golden(change_order_id).options]
    second = [o.model_dump() for o in run_pipeline(change_order_id).options]
    assert first == second
