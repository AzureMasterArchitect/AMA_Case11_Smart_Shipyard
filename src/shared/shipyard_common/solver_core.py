"""CP-SAT recovery model with three strategies (FR-08, NFR-02).

Strategy levers (Specification/07-agents.md, "Recovery strategies"):

| Lever                                   | resequence_overtime | dock_swap | absorb |
|-----------------------------------------|---------------------|-----------|--------|
| Resequencing (precedence/resource feasible) | yes             | yes       | yes    |
| Overtime on eligible in-house activities | yes                | yes       | no     |
| Compliant partner counter-offers (paid)  | optional           | optional  | no     |
| Float-out <= dock booking end            | hard               | relaxed   | hard   |
| In-dock outfitting (swap lever)          | no                 | forced    | no     |

Objective (lexicographic via weights): late-day cost + added cost (kUSD), then
the hull finish day, then the sum of start days. One search worker, a fixed seed
and a deterministic time limit make results reproducible.
"""

from __future__ import annotations

import time

from .contracts import (
    CostItem,
    ScheduleChange,
    ScheduledActivity,
    SolverOption,
    SolverRequest,
    SolverResponse,
    SolverStats,
    Strategy,
)
from .scheduling import HORIZON_DAYS, day_to_date, finish_day_to_date

_STATUS = {0: "UNKNOWN", 1: "MODEL_INVALID", 2: "FEASIBLE", 3: "INFEASIBLE", 4: "OPTIMAL"}


def solve(request: SolverRequest) -> SolverResponse:
    options = [solve_strategy(request, strategy) for strategy in request.strategies]
    return SolverResponse(
        run_id=request.run_id, hull_id=request.hull_id, days_at_risk=request.days_at_risk, options=options
    )


def solve_strategy(request: SolverRequest, strategy: Strategy) -> SolverOption:
    from ortools.sat.python import cp_model  # imported lazily: only solver hosts need OR-Tools

    _validate_costs(request)
    model = cp_model.CpModel()
    horizon = HORIZON_DAYS
    allow_overtime = strategy in ("resequence_overtime", "dock_swap")
    allow_counter = strategy in ("resequence_overtime", "dock_swap")
    swap = strategy == "dock_swap"
    terms = {t.activity_id: t for t in request.partner_terms}
    acts = {a.activity_id: a for a in request.activities}

    start, end, duration, interval, overtime, use_counter = {}, {}, {}, {}, {}, {}
    cost_terms_k = []
    for act in request.activities:
        aid = act.activity_id
        base = act.duration_days
        term = terms.get(aid)
        start[aid] = model.new_int_var(0, horizon, f"s_{aid}")
        end[aid] = model.new_int_var(0, horizon, f"e_{aid}")
        ot_max = min(act.overtime_max_days, base - 1) if allow_overtime else 0
        overtime[aid] = model.new_int_var(0, max(0, ot_max), f"ot_{aid}")
        if ot_max > 0:
            cost_terms_k.append(overtime[aid] * (act.overtime_cost_per_day_usd // 1000))
        dur_expr = base - overtime[aid]
        if term is not None:
            model.add(start[aid] >= term.window.earliest_start_day)
            model.add(end[aid] <= term.window.latest_finish_day)
            if allow_counter and term.outcome == "COUNTERED" and term.counter is not None:
                c = term.counter
                use_counter[aid] = model.new_bool_var(f"counter_{aid}")
                dur_expr = dur_expr - use_counter[aid] * (base - c.duration_days)
                model.add(start[aid] >= c.earliest_start_day).only_enforce_if(use_counter[aid])
                model.add(end[aid] <= c.latest_finish_day).only_enforce_if(use_counter[aid])
                cost_terms_k.append(use_counter[aid] * (c.added_cost_usd // 1000))
        duration[aid] = model.new_int_var(1, horizon, f"d_{aid}")
        model.add(duration[aid] == dur_expr)
        interval[aid] = model.new_interval_var(start[aid], duration[aid], end[aid], f"i_{aid}")
        if act.fixed_start_day is not None:
            model.add(start[aid] == act.fixed_start_day)

    for act in request.activities:
        preds = act.predecessors
        if swap and act.activity_id == request.dock.swap.in_dock_activity_id:
            preds = request.dock.swap.in_dock_predecessors
        for pred in preds:
            model.add(start[act.activity_id] >= end[pred])

    crane = [interval[a] for a, act in acts.items() if act.uses_crane]
    if crane:
        if request.crane_capacity == 1:
            model.add_no_overlap(crane)
        else:
            model.add_cumulative(crane, [1] * len(crane), request.crane_capacity)

    welding = [a for a, act in acts.items() if act.certified_welders > 0]
    if welding:
        intervals = [interval[a] for a in welding]
        demands = [acts[a].certified_welders for a in welding]
        cap = request.welder_capacity
        for i, exc in enumerate(cap.exceptions):
            reduction = cap.default - exc.capacity
            if reduction > 0:
                length = exc.to_day - exc.from_day
                intervals.append(model.new_fixed_size_interval_var(exc.from_day, length, f"cap_{i}"))
                demands.append(reduction)
        model.add_cumulative(intervals, demands, cap.default)

    float_out = request.dock.float_out_activity_id
    if not swap:
        model.add(end[float_out] <= request.dock.dock_booking_end_day)
    if swap:
        cost_terms_k.append(request.dock.swap.fee_usd // 1000)

    last = request.last_activity_id
    late = model.new_int_var(0, horizon, "late")
    model.add_max_equality(late, [end[last] - request.delivery_day, 0])

    n = len(request.activities)
    w3 = 1
    w2 = n * horizon + 1
    w1 = horizon * w2 + n * horizon + 1
    primary = late * (request.cost_model.late_day_cost_usd // 1000) + sum(cost_terms_k)
    model.minimize(primary * w1 + end[last] * w2 + sum(start.values()) * w3)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = request.seed
    solver.parameters.max_deterministic_time = request.max_deterministic_time
    t0 = time.perf_counter()
    status = solver.solve(model)
    wall_ms = int((time.perf_counter() - t0) * 1000)
    status_name = _STATUS.get(status, "UNKNOWN")
    stats = SolverStats(
        status=status_name,
        objective=int(solver.objective_value) if status_name in ("OPTIMAL", "FEASIBLE") else None,
        deterministic_time=round(solver.deterministic_time, 4),
        wall_time_ms=wall_ms,
        num_branches=solver.num_branches,
    )
    if status_name not in ("OPTIMAL", "FEASIBLE"):
        return SolverOption(strategy=strategy, feasible=False, stats=stats)

    plan_start = request.plan_start_date
    schedule: list[ScheduledActivity] = []
    changes: list[ScheduleChange] = []
    cost_items: list[CostItem] = []
    for act in request.activities:
        aid = act.activity_id
        s, e, ot = solver.value(start[aid]), solver.value(end[aid]), solver.value(overtime[aid])
        schedule.append(
            ScheduledActivity(
                activity_id=aid,
                start_day=s,
                finish_day=e,
                start_date=day_to_date(plan_start, s),
                finish_date=finish_day_to_date(plan_start, e),
                overtime_days=ot,
            )
        )
        if s != act.baseline_start_day or e != act.baseline_finish_day:
            changes.append(
                ScheduleChange(
                    activity_id=aid,
                    from_start_day=act.baseline_start_day,
                    to_start_day=s,
                    from_finish_day=act.baseline_finish_day,
                    to_finish_day=e,
                )
            )
        if ot:
            cost_items.append(CostItem(kind="overtime", reference=aid, amount_usd=ot * act.overtime_cost_per_day_usd))
        if aid in use_counter and solver.value(use_counter[aid]):
            counter = terms[aid].counter
            assert counter is not None
            cost_items.append(
                CostItem(kind="partner_counter_offer", reference=terms[aid].wp_id, amount_usd=counter.added_cost_usd)
            )
    bookings_changed = 0
    if swap:
        cost_items.append(
            CostItem(kind="dock_swap_fee", reference=request.dock.swap.booking_id, amount_usd=request.dock.swap.fee_usd)
        )
        bookings_changed = 1
    late_days = solver.value(late)
    finish = solver.value(end[last])
    return SolverOption(
        strategy=strategy,
        feasible=True,
        projected_finish_day=finish,
        projected_delivery_date=day_to_date(plan_start, finish),
        late_days=late_days,
        days_recovered=request.days_at_risk - late_days,
        added_cost_usd=sum(c.amount_usd for c in cost_items),
        cost_items=cost_items,
        dock_bookings_changed=bookings_changed,
        dock_adherence=round(1 - bookings_changed / request.dock.other_hull_bookings, 3),
        float_out_day=solver.value(end[float_out]),
        schedule=schedule,
        changes=changes,
        stats=stats,
    )


def _validate_costs(request: SolverRequest) -> None:
    """Costs must be whole thousands of USD so that the kUSD objective is exact."""
    amounts = [request.cost_model.late_day_cost_usd, request.dock.swap.fee_usd]
    amounts += [a.overtime_cost_per_day_usd for a in request.activities]
    amounts += [t.counter.added_cost_usd for t in request.partner_terms if t.counter]
    bad = [x for x in amounts if x % 1000]
    if bad:
        raise ValueError(f"Costs must be multiples of USD 1,000: {bad}")
