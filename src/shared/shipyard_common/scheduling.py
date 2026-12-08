"""Deterministic scheduling core (Specification/07-agents.md, "Scheduling model").

Day indexes are integers relative to the hull's ``planStartDate`` (day 0).
An activity with start ``s`` and duration ``d`` occupies days ``s .. s+d-1``,
so its ``finish_day`` is *exclusive* (``s + d``). External APIs use ISO dates.
The inclusive last working day is ``plan_start + finish_day - 1``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from .contracts import Activity, CapacityException, CapacityProfile, ImpactDelta, Welder

HORIZON_DAYS = 200


def day_to_date(plan_start: date, day: int) -> date:
    return plan_start + timedelta(days=day)


def finish_day_to_date(plan_start: date, finish_day_exclusive: int) -> date:
    """Last working day (inclusive) for an exclusive finish day index."""
    return plan_start + timedelta(days=finish_day_exclusive - 1)


def date_to_day(plan_start: date, value: date) -> int:
    return (value - plan_start).days


@dataclass(frozen=True)
class ProjectedActivity:
    activity_id: str
    start_day: int
    finish_day: int


@dataclass(frozen=True)
class Projection:
    activities: dict[str, ProjectedActivity]
    finish_day: int
    late_days: int
    float_out_day: int


def impacted_durations(activities: Iterable[Activity], delta: ImpactDelta | None) -> dict[str, int]:
    deltas = {item.activity_id: item.duration_delta_days for item in (delta.items if delta else [])}
    return {a.activity_id: max(1, a.duration_days + deltas.get(a.activity_id, 0)) for a in activities}


def priority_order(activities: Iterable[Activity]) -> list[Activity]:
    """Fixed priority for the serial schedule generation scheme: baseline start, then ID."""
    return sorted(activities, key=lambda a: (a.baseline_start_day, a.activity_id))


def project_schedule(
    activities: list[Activity],
    durations: Mapping[str, int],
    welder_capacity: CapacityProfile,
    *,
    delivery_day: int,
    last_activity_id: str = "A12",
    float_out_activity_id: str = "A09",
    crane_capacity: int = 1,
) -> Projection:
    """Serial schedule generation (SSGS) with baseline priorities - "no recovery" projection.

    Used by the Delivery Risk Agent to compute days at risk (FR-03). Resources:
    the shared goliath crane (unary) and certified welders (capacity profile).
    In-progress activities keep their actual start.
    """
    welder_use = [0] * HORIZON_DAYS
    crane_use = [0] * HORIZON_DAYS
    result: dict[str, ProjectedActivity] = {}
    for act in priority_order(activities):
        duration = durations[act.activity_id]
        missing = [p for p in act.predecessors if p not in result]
        if missing:
            raise ValueError(f"{act.activity_id}: predecessors {missing} not scheduled (cycle or bad priority)")
        earliest = max((result[p].finish_day for p in act.predecessors), default=0)
        if act.status == "IN_PROGRESS" and act.actual_start_day is not None:
            earliest = act.actual_start_day
        start = earliest
        while not _fits(act, start, duration, welder_use, crane_use, welder_capacity, crane_capacity):
            start += 1
            if start + duration >= HORIZON_DAYS:
                raise ValueError(f"{act.activity_id}: no feasible slot within horizon")
        for day in range(start, start + duration):
            welder_use[day] += act.certified_welders
            if act.uses_crane:
                crane_use[day] += 1
        result[act.activity_id] = ProjectedActivity(act.activity_id, start, start + duration)
    finish = result[last_activity_id].finish_day
    return Projection(
        activities=result,
        finish_day=finish,
        late_days=max(0, finish - delivery_day),
        float_out_day=result[float_out_activity_id].finish_day,
    )


def _fits(
    act: Activity,
    start: int,
    duration: int,
    welder_use: list[int],
    crane_use: list[int],
    welder_capacity: CapacityProfile,
    crane_capacity: int,
) -> bool:
    for day in range(start, start + duration):
        if act.certified_welders and welder_use[day] + act.certified_welders > welder_capacity.at(day):
            return False
        if act.uses_crane and crane_use[day] + 1 > crane_capacity:
            return False
    return True


def welder_capacity_profile(welders: Iterable[Welder], plan_start: date) -> CapacityProfile:
    """Certified hot-work welder capacity per day, from the pseudonymised roster (FR-07)."""
    certified = [w for w in welders if w.hot_work_certified]
    default = len(certified)
    unavailable_by_day: dict[int, int] = {}
    for welder in certified:
        days: set[int] = set()
        for exc in welder.unavailable:
            first = date_to_day(plan_start, exc.from_date)
            last = date_to_day(plan_start, exc.to_date)
            days.update(range(first, last + 1))
        for day in days:
            unavailable_by_day[day] = unavailable_by_day.get(day, 0) + 1
    exceptions: list[CapacityException] = []
    for day in sorted(unavailable_by_day):
        capacity = default - unavailable_by_day[day]
        if exceptions and exceptions[-1].to_day == day and exceptions[-1].capacity == capacity:
            exceptions[-1] = CapacityException(from_day=exceptions[-1].from_day, to_day=day + 1, capacity=capacity)
        else:
            exceptions.append(CapacityException(from_day=day, to_day=day + 1, capacity=capacity))
    return CapacityProfile(default=default, exceptions=exceptions)


def exposure_range(days_at_risk: int, low_per_day: int, high_per_day: int) -> tuple[int, int]:
    return days_at_risk * low_per_day, days_at_risk * high_per_day


def hull_status(late_days: int, days_at_risk: int) -> str:
    if late_days <= 0:
        return "green"
    if late_days < days_at_risk:
        return "amber"
    return "red"
