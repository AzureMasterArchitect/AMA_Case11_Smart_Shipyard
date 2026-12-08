"""Deterministic planning pipeline shared by the Orchestrator, offline mode, tests and evals.

Every number shown in the demo comes from these functions (ASM-05, NFR-02).
LLMs only narrate them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from .contracts import (
    Activity,
    Contract,
    CostModel,
    Dock,
    DockModel,
    DockSwapLever,
    EvidenceItem,
    Hull,
    ImpactDelta,
    NegotiationOutcome,
    PartnerTerms,
    Permit,
    Proposal,
    RankedOption,
    SafetyAssessment,
    SolverActivity,
    SolverOption,
    SolverRequest,
    SolverResponse,
    Subcontractor,
    Welder,
    WorkPackage,
    WorkPackageRequest,
)
from .offers import build_wp_request, requested_window_days
from .ranking import STRATEGY_TITLES, rank_options
from .scheduling import (
    Projection,
    date_to_day,
    day_to_date,
    exposure_range,
    impacted_durations,
    project_schedule,
    welder_capacity_profile,
)

DOCK_SWAP_FEE_USD = 450_000
DOCK_DISRUPTION_PENALTY_USD = 3_500_000
SWAP_BOOKING_ID = "BK-02"
IN_DOCK_ACTIVITY_ID = "A10"
IN_DOCK_PREDECESSORS = ["A05", "A07"]


@dataclass
class PlanningData:
    hull: Hull
    activities: list[Activity]
    docks: list[Dock]
    contracts: dict[str, Contract]
    work_packages: list[WorkPackage]
    permits: list[Permit]
    welders: list[Welder]
    subcontractors: dict[str, Subcontractor] = field(default_factory=dict)

    @classmethod
    def from_documents(cls, docs: dict[str, list[dict[str, Any]]], hull_id: str = "H-2601") -> PlanningData:
        hull = next(Hull.model_validate(h) for h in docs["hulls"] if h["hullId"] == hull_id)
        return cls(
            hull=hull,
            activities=[Activity.model_validate(a) for a in docs["activities"] if a["hullId"] == hull_id],
            docks=[Dock.model_validate(d) for d in docs["docks"]],
            contracts={c["contractId"]: Contract.model_validate(c) for c in docs["contracts"]},
            work_packages=[WorkPackage.model_validate(w) for w in docs["workPackages"] if w["hullId"] == hull_id],
            permits=[Permit.model_validate(p) for p in docs["permits"]],
            welders=[Welder.model_validate(w) for w in docs["welders"]],
            subcontractors={s["subcontractorId"]: Subcontractor.model_validate(s) for s in docs["subcontractors"]},
        )

    @property
    def plan_start(self) -> date:
        return self.hull.plan_start_date

    @property
    def status_day(self) -> int:
        return date_to_day(self.plan_start, self.hull.status_date)

    def activity(self, activity_id: str) -> Activity:
        return next(a for a in self.activities if a.activity_id == activity_id)

    def dock_booking_end_day(self) -> int:
        bookings = [b for d in self.docks if d.kind == "DRY_DOCK" for b in d.bookings if b.hull_id == self.hull.hull_id]
        return max(b.finish_day for b in bookings)

    def other_hull_bookings(self) -> int:
        return sum(1 for d in self.docks for b in d.bookings if b.hull_id != self.hull.hull_id)


def project(data: PlanningData, delta: ImpactDelta | None) -> Projection:
    capacity = welder_capacity_profile(data.welders, data.plan_start)
    return project_schedule(
        data.activities,
        impacted_durations(data.activities, delta),
        capacity,
        delivery_day=data.hull.contractual_delivery_day,
        last_activity_id=data.hull.last_activity_id,
        float_out_activity_id=data.hull.float_out_activity_id,
    )


def affected_work_packages(data: PlanningData, projection: Projection) -> list[WorkPackage]:
    """Work packages whose projected window differs from the current plan."""
    affected = []
    for wp in sorted(data.work_packages, key=lambda w: w.wp_id):
        act = data.activity(wp.activity_id)
        proj = projection.activities[wp.activity_id]
        if (proj.start_day, proj.finish_day) != (act.planned_start_day, act.planned_finish_day):
            affected.append(wp)
    return affected


def negotiation_request(data: PlanningData, wp: WorkPackage, projection: Projection) -> WorkPackageRequest:
    """Window from the contract envelope; quantities scaled by impacted/base duration."""
    act = data.activity(wp.activity_id)
    proj = projection.activities[wp.activity_id]
    contract = data.contracts[wp.contract_id]
    window = requested_window_days(proj, contract, data.status_day)
    ratio = (proj.finish_day - proj.start_day) / act.duration_days
    quantities = {k: _tidy(v * ratio) for k, v in wp.quantities.items()}
    scaled = wp.model_copy(update={"quantities": quantities})
    return build_wp_request(scaled, window, data.plan_start)


def _tidy(value: float) -> float:
    rounded = round(value, 1)
    return float(int(rounded)) if rounded.is_integer() else rounded


def solver_request(
    data: PlanningData,
    delta: ImpactDelta,
    projection: Projection,
    safety: SafetyAssessment,
    terms: list[PartnerTerms],
    run_id: str,
) -> SolverRequest:
    durations = impacted_durations(data.activities, delta)
    activities = [
        SolverActivity(
            activity_id=a.activity_id,
            name=a.name,
            duration_days=durations[a.activity_id],
            predecessors=a.predecessors,
            uses_crane=a.uses_crane,
            certified_welders=a.certified_welders,
            overtime_max_days=a.overtime_max_days,
            overtime_cost_per_day_usd=a.overtime_cost_per_day_usd,
            baseline_start_day=a.planned_start_day,
            baseline_finish_day=a.planned_finish_day,
            fixed_start_day=a.actual_start_day if a.status == "IN_PROGRESS" else None,
            wp_id=a.wp_id,
        )
        for a in sorted(data.activities, key=lambda x: x.activity_id)
    ]
    return SolverRequest(
        run_id=run_id,
        hull_id=data.hull.hull_id,
        plan_start_date=data.plan_start,
        delivery_day=data.hull.contractual_delivery_day,
        days_at_risk=projection.late_days,
        last_activity_id=data.hull.last_activity_id,
        activities=activities,
        welder_capacity=safety.welder_capacity,
        partner_terms=sorted(terms, key=lambda t: t.activity_id),
        dock=DockModel(
            float_out_activity_id=data.hull.float_out_activity_id,
            dock_booking_end_day=data.dock_booking_end_day(),
            swap=DockSwapLever(
                booking_id=SWAP_BOOKING_ID,
                fee_usd=DOCK_SWAP_FEE_USD,
                in_dock_activity_id=IN_DOCK_ACTIVITY_ID,
                in_dock_predecessors=IN_DOCK_PREDECESSORS,
            ),
            other_hull_bookings=data.other_hull_bookings(),
        ),
        cost_model=CostModel(
            late_day_cost_usd=data.hull.late_day_cost_usd_mid,
            dock_disruption_penalty_usd=DOCK_DISRUPTION_PENALTY_USD,
        ),
    )


def _usd(value: int) -> str:
    return f"USD {value:,.0f}"


def option_evidence(
    data: PlanningData,
    option: SolverOption,
    delta: ImpactDelta,
    safety: SafetyAssessment,
    outcomes: list[NegotiationOutcome],
    clause_text: dict[str, str] | None = None,
) -> list[EvidenceItem]:
    """Deterministic evidence list for one option (FR-09). Clause text comes from the knowledge index."""
    clause_text = clause_text or {}
    items: list[EvidenceItem] = [
        EvidenceItem(
            kind="impact",
            ref=delta.change_order_id,
            summary="Impact delta: " + ", ".join(f"{i.activity_id} +{i.duration_delta_days} d" for i in delta.items),
            source="design-change-agent",
        ),
        EvidenceItem(
            kind="solver",
            ref=f"cp-sat:{option.strategy}",
            summary=(
                f"CP-SAT {option.stats.status}: finish {option.projected_delivery_date}, "
                f"{option.late_days} late days, {option.days_recovered} days recovered"
            ),
            source="solver",
        ),
    ]
    used_counters = {c.reference for c in option.cost_items if c.kind == "partner_counter_offer"}
    for out in sorted(outcomes, key=lambda o: o.wp_id):
        contract = data.contracts[next(w.contract_id for w in data.work_packages if w.wp_id == out.wp_id)]
        if out.outcome == "ACCEPTED":
            summary = f"{out.subcontractor_id} accepted window {out.request.window.start}..{out.request.window.finish}"
        elif out.outcome == "COUNTERED":
            assert out.offer is not None and out.check is not None
            used = "used" if out.wp_id in used_counters else "not used (contract terms apply)"
            summary = (
                f"{out.subcontractor_id} counter-offer {out.offer.duration_days} d from {out.offer.window.start}, "
                f"+{out.offer.price_delta_pct:g}% ({_usd(out.check.price_delta_usd)}), compliant - {used}"
            )
        elif out.outcome == "REJECTED":
            codes = ", ".join(sorted({v.code for v in (out.check.violations if out.check else [])}))
            summary = f"{out.subcontractor_id} offer rejected ({codes}); contract terms apply"
        else:
            summary = f"{out.subcontractor_id} did not reply; contract terms apply"
        items.append(EvidenceItem(kind="offer", ref=out.wp_id, summary=summary, source="negotiation-agent"))
        clause_ids = {c.clause_id for c in contract.clauses if c.topic == "WINDOW"}
        if out.check:
            clause_ids |= {v.clause_id for v in out.check.violations if v.clause_id}
        if out.wp_id in used_counters:
            clause_ids |= {c.clause_id for c in contract.clauses if c.topic == "PRICE"}
        for clause_id in sorted(clause_ids):
            clause = next(c for c in contract.clauses if c.clause_id == clause_id)
            items.append(
                EvidenceItem(
                    kind="contract_clause",
                    ref=clause_id,
                    summary=clause_text.get(clause_id, f"{clause.title}: {clause.text}"),
                    source="knowledge",
                )
            )
    cap = safety.welder_capacity
    dips = ", ".join(
        f"{e.capacity} on {day_to_date(data.plan_start, e.from_day)}..{day_to_date(data.plan_start, e.to_day - 1)}"
        for e in cap.exceptions
    )
    items.append(
        EvidenceItem(
            kind="capacity",
            ref="HW-03",
            summary=f"Certified welders: {cap.default}/day" + (f"; {dips}" if dips else ""),
            source="yard-tools:get_welder_roster",
        )
    )
    for hold in safety.holds:
        items.append(
            EvidenceItem(
                kind="permit", ref=hold.permit_id or hold.zone, summary=hold.reason, source="yard-tools:get_permits"
            )
        )
    for rule_id in safety.rule_ids:
        items.append(
            EvidenceItem(
                kind="hot_work_rule", ref=rule_id, summary=clause_text.get(rule_id, rule_id), source="knowledge"
            )
        )
    return items


def template_narrative(option: SolverOption, days_at_risk: int) -> str:
    moved_earlier = [c.activity_id for c in option.changes if c.to_start_day < c.from_start_day]
    parts = [
        f"{STRATEGY_TITLES[option.strategy]} recovers {option.days_recovered} of {days_at_risk} days at risk "
        f"for {_usd(option.added_cost_usd or 0)} added cost; delivery {option.projected_delivery_date}."
    ]
    if moved_earlier:
        parts.append("Pulled forward: " + ", ".join(moved_earlier) + ".")
    for item in option.cost_items:
        if item.kind == "overtime":
            parts.append(f"Overtime on {item.reference} ({_usd(item.amount_usd)}).")
        elif item.kind == "partner_counter_offer":
            parts.append(f"Uses the compliant counter-offer for {item.reference} ({_usd(item.amount_usd)}).")
        elif item.kind == "dock_swap_fee":
            parts.append(f"Moves booking {item.reference} (H-2603 keel laying) to DOCK-2 ({_usd(item.amount_usd)}).")
    if option.dock_bookings_changed == 0:
        parts.append("All other-hull dock bookings are kept.")
    return " ".join(parts)


def rank_and_build_options(
    data: PlanningData,
    response: SolverResponse,
    delta: ImpactDelta,
    safety: SafetyAssessment,
    outcomes: list[NegotiationOutcome],
    clause_text: dict[str, str] | None = None,
) -> list[RankedOption]:
    ranked = rank_options(response.options, data.hull.late_day_cost_usd_mid, DOCK_DISRUPTION_PENALTY_USD)
    options: list[RankedOption] = []
    for rank, score, opt in ranked:
        if not opt.feasible:
            continue
        preconditions = [hold.required_action for hold in safety.holds]
        if opt.strategy == "dock_swap":
            preconditions.append("Dock planner confirms moving booking BK-02 (H-2603 keel laying) to DOCK-2.")
        options.append(
            RankedOption(
                option_id=f"OPT-{rank}",
                rank=rank,
                strategy=opt.strategy,
                title=STRATEGY_TITLES[opt.strategy],
                days_recovered=opt.days_recovered or 0,
                late_days=opt.late_days or 0,
                added_cost_usd=opt.added_cost_usd or 0,
                dock_adherence=opt.dock_adherence if opt.dock_adherence is not None else 1.0,
                dock_bookings_changed=opt.dock_bookings_changed or 0,
                score_usd=score,
                projected_delivery_date=opt.projected_delivery_date or data.plan_start,
                narrative=template_narrative(opt, response.days_at_risk),
                preconditions=preconditions,
                evidence=option_evidence(data, opt, delta, safety, outcomes, clause_text),
                schedule=opt.schedule,
                changes=opt.changes,
                cost_items=opt.cost_items,
            )
        )
    return options


def proposal_id_for(run_id: str) -> str:
    return "prop-" + run_id.removeprefix("run-")


def build_proposal(
    data: PlanningData,
    run_id: str,
    change_order_id: str,
    days_at_risk: int,
    options: list[RankedOption],
    trace_id: str | None = None,
    created_at: datetime | None = None,
) -> Proposal:
    low, high = exposure_range(days_at_risk, data.hull.late_day_cost_usd_low, data.hull.late_day_cost_usd_high)
    pid = proposal_id_for(run_id)
    return Proposal(
        id=pid,
        proposal_id=pid,
        run_id=run_id,
        hull_id=data.hull.hull_id,
        change_order_id=change_order_id,
        created_at=created_at or datetime.now(UTC),
        days_at_risk=days_at_risk,
        exposure_usd_low=low,
        exposure_usd_high=high,
        options=options,
        base_schedule_version=data.hull.current_schedule_version,
        trace_id=trace_id,
    )
