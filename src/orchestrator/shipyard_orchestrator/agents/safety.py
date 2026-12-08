"""Skill & Safety Sequencing Agent (FR-07): hot-work holds and certified-welder capacity.

Specification/07-agents.md section 6. The agent only reads permits; it never issues or changes them.
"""

from __future__ import annotations

from agent_framework import WorkflowContext, handler
from shipyard_common import safety
from shipyard_common.contracts import CapacityProfile, EvidenceItem
from shipyard_common.scheduling import day_to_date

from ..messages import RiskAssessed, SafetyDone
from . import ServiceExecutor

AGENT = "safety-agent"
IDENTITY = "safety"


def capacity_text(profile: CapacityProfile, plan_start) -> str:  # type: ignore[no-untyped-def]
    parts = []
    for exc in profile.exceptions:
        first, last = exc.from_day, exc.to_day - 1
        days = f"day {first}" if first == last else f"days {first}–{last}"
        span = (
            f"{day_to_date(plan_start, first)}"
            if first == last
            else f"{day_to_date(plan_start, first)} … {day_to_date(plan_start, last)}"
        )
        parts.append(f"{exc.capacity} on {days} ({span})")
    return f"{profile.default} by default" + (f"; {'; '.join(parts)}" if parts else "")


class Safety(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("safety", services)

    @handler
    async def run(self, msg: RiskAssessed, ctx: WorkflowContext[SafetyDone]) -> None:
        s = self.services
        base = msg.context.planning_data()
        projection = msg.projected()
        delivery = day_to_date(base.plan_start, projection.finish_day)
        permits_result = await s.tool(
            AGENT,
            IDENTITY,
            "get_permits",
            {"fromDate": base.hull.status_date.isoformat(), "toDate": delivery.isoformat()},
        )
        roster = await s.tool(AGENT, IDENTITY, "get_welder_roster", {})
        permits = permits_result.get("permits", [])
        data = msg.context.planning_data(permits=permits, welders=roster.get("welders", []))
        assessment = safety.assess(data.activities, projection, data.permits, data.welders, data.plan_start)
        for hold in assessment.holds:
            s.emit(
                "hold.applied",
                AGENT,
                f"Hot work {hold.activity_id} held from {hold.held_from} in {hold.zone}",
                f"{hold.reason} {hold.required_action}",
                level="warning",
                evidence=[
                    EvidenceItem(
                        kind="permit",
                        ref=hold.permit_id or hold.zone,
                        summary=hold.reason,
                        source="yard-tools:get_permits",
                    ),
                    EvidenceItem(kind="hot_work_rule", ref=safety.HOT_WORK_PERMIT_RULE, summary="Hot-work permit rule"),
                ],
                data={
                    "activityId": hold.activity_id,
                    "zone": hold.zone,
                    "permitId": hold.permit_id,
                    "permitValidTo": hold.permit_valid_to.isoformat() if hold.permit_valid_to else None,
                    "heldFrom": hold.held_from.isoformat(),
                    "requiredAction": hold.required_action,
                },
            )
        capacity = capacity_text(assessment.welder_capacity, data.plan_start)
        holds = len(assessment.holds)
        rules = ", ".join(assessment.rule_ids or [safety.HOT_WORK_PERMIT_RULE, safety.CERTIFIED_WELDER_RULE])
        s.message(
            AGENT,
            f"Certified hot-work welders: {capacity}; {holds} hot-work hold{'s' if holds != 1 else ''}",
            f"Capacity from the pseudonymised roster ({len(data.welders)} welders); permits checked from "
            f"{base.hull.status_date} to {delivery}. Rules {rules}. Permits are never issued by an agent.",
            evidence=[
                EvidenceItem(
                    kind="capacity",
                    ref=safety.CERTIFIED_WELDER_RULE,
                    summary=f"Certified welders: {capacity}",
                    source="yard-tools:get_welder_roster",
                )
            ],
        )
        await ctx.send_message(SafetyDone(assessed=msg, permits=permits, safety=assessment))
