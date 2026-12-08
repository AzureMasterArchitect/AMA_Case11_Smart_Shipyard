"""Skill & safety sequencing rules (FR-07): hot-work holds and certified-welder capacity."""

from __future__ import annotations

from datetime import date

from .contracts import Activity, HotWorkHold, Permit, SafetyAssessment, Welder
from .scheduling import Projection, day_to_date, finish_day_to_date, welder_capacity_profile

HOT_WORK_PERMIT_RULE = "HW-01"
CERTIFIED_WELDER_RULE = "HW-03"


def assess(
    activities: list[Activity],
    projection: Projection,
    permits: list[Permit],
    welders: list[Welder],
    plan_start: date,
) -> SafetyAssessment:
    """Holds hot work whose projected window is not covered by an active hot-work permit for its zone.

    The assessment is read-only: it never issues or changes permits.
    """
    holds: list[HotWorkHold] = []
    for act in sorted(activities, key=lambda a: a.activity_id):
        if not act.hot_work:
            continue
        proj = projection.activities[act.activity_id]
        first = day_to_date(plan_start, proj.start_day)
        last = finish_day_to_date(plan_start, proj.finish_day)
        zone_permits = sorted(
            (p for p in permits if p.permit_type == "HOT_WORK" and p.zone == act.zone and p.status == "ACTIVE"),
            key=lambda p: (p.valid_from, p.permit_id),
        )
        covering = [p for p in zone_permits if p.valid_from <= first and p.valid_to >= last]
        if covering:
            continue
        current = next((p for p in zone_permits if p.valid_from <= first <= p.valid_to), None)
        held_from = first
        if current is not None:
            held_from = date.fromordinal(current.valid_to.toordinal() + 1)
        holds.append(
            HotWorkHold(
                activity_id=act.activity_id,
                zone=act.zone,
                permit_id=current.permit_id if current else None,
                permit_valid_to=current.valid_to if current else None,
                held_from=held_from,
                reason=(
                    f"Hot work {act.activity_id} ({first}..{last}) is not covered by an active hot-work permit "
                    f"for {act.zone}" + (f"; {current.permit_id} is valid to {current.valid_to}." if current else ".")
                ),
                required_action=f"Safety officer must issue a hot-work permit for {act.zone} from {held_from}.",
            )
        )
    return SafetyAssessment(
        welder_capacity=welder_capacity_profile(welders, plan_start),
        holds=holds,
        rule_ids=[HOT_WORK_PERMIT_RULE, CERTIFIED_WELDER_RULE],
    )
