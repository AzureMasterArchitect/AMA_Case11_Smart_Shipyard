"""Delivery Risk Agent: initial risk (FR-03) and ranking with the proposal (FR-09, FR-10).

Specification/07-agents.md section 4.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from agent_framework import WorkflowContext, handler
from shipyard_common import planning
from shipyard_common.contracts import EvidenceItem, Proposal, RankedOption
from shipyard_common.scheduling import day_to_date, exposure_range, hull_status

from ..messages import ImpactReceived, ProposalReady, RiskAssessed, SolvedOptions, projection_to_dict
from ..narration import briefing_facts, option_facts, proposal_context, template_briefing, usd_millions
from . import ServiceExecutor, usd

AGENT = "risk-agent"
IDENTITY = "risk"
HOT_WORK_RULES = ["HW-01", "HW-03"]


def mes_summary(progress: list[dict]) -> str:
    parts = []
    for row in sorted(progress, key=lambda r: r.get("activityId", "")):
        pct = int(row.get("percentComplete", 0))
        state = "complete" if pct >= 100 else "in progress"
        parts.append(f"{row.get('activityId')} {state} ({pct}% complete as of {row.get('asOf')})")
    return "; ".join(parts)


class RiskInitial(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("risk_initial", services)

    @handler
    async def run(self, msg: ImpactReceived, ctx: WorkflowContext[RiskAssessed]) -> None:
        s = self.services
        hull_id = msg.context.hull_id
        roster = await s.tool(AGENT, IDENTITY, "get_welder_roster", {})
        mes = await s.tool(AGENT, IDENTITY, "get_mes_progress", {"hullId": hull_id})
        context = msg.context.with_documents(welders=roster.get("welders", []), mesProgress=mes.get("progress", []))
        data = context.planning_data()
        projection = planning.project(data, msg.delta)
        days = projection.late_days
        low, high = exposure_range(days, data.hull.late_day_cost_usd_low, data.hull.late_day_cost_usd_high)
        status = hull_status(days, days)
        delivery = day_to_date(data.plan_start, projection.finish_day)
        contractual = day_to_date(data.plan_start, data.hull.contractual_delivery_day)
        if days > 0:
            title = f"{hull_id}: {days} days at risk, exposure USD {usd_millions(low)}–{usd_millions(high)}"
        else:
            title = f"{hull_id}: no delivery risk, projected delivery {delivery}"
        detail = (
            f"Projected delivery {delivery} (finish day {projection.finish_day}) vs contractual {contractual} "
            f"(day {data.hull.contractual_delivery_day}); float-out day {projection.float_out_day}; "
            f"hull status {status}."
        )
        progress = mes_summary(mes.get("progress", []))
        if progress:
            detail += f" MES: {progress}."
        s.emit(
            "risk.updated",
            AGENT,
            title,
            detail,
            level="error" if days > 0 else "success",
            evidence=[
                EvidenceItem(
                    kind="impact",
                    ref=msg.delta.change_order_id,
                    summary="Impact delta: "
                    + ", ".join(f"{i.activity_id} {i.duration_delta_days:+d} d" for i in msg.delta.items),
                    source="design-change-agent",
                )
            ],
            data={
                "hullId": hull_id,
                "daysAtRisk": days,
                "projectedFinishDay": projection.finish_day,
                "projectedDeliveryDate": delivery.isoformat(),
                "floatOutDay": projection.float_out_day,
                "exposureUsdLow": low,
                "exposureUsdHigh": high,
                "hullStatus": status,
            },
        )
        await s.update_run(days_at_risk=days, hull_status=status)
        if days > 0:
            await s.change_stage("agents_replan")
        await ctx.send_message(
            RiskAssessed(
                context=context,
                delta=msg.delta,
                days_at_risk=days,
                projection=projection_to_dict(projection),
                hull_status=status,
            )
        )


class RiskRank(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("risk_rank", services)

    async def _clause_text(self, msg: SolvedOptions) -> dict[str, str] | None:
        s = self.services
        data = msg.assessed.context.planning_data()
        contract_ids = {wp.contract_id for wp in data.work_packages if wp.wp_id in {o.wp_id for o in msg.outcomes}}
        ref_ids = sorted({c.clause_id for cid in contract_ids for c in data.contracts[cid].clauses})
        ref_ids += HOT_WORK_RULES
        text = await s.adapters.knowledge.lookup(ref_ids)
        if text is None:
            s.message(
                AGENT,
                "Knowledge lookup unavailable: using clause text from the contract documents",
                "The knowledge index did not answer within 10 s; evidence cites the contract documents instead.",
                level="warning",
            )
        return text

    @handler
    async def run(self, msg: SolvedOptions, ctx: WorkflowContext[ProposalReady]) -> None:
        s = self.services
        assessed = msg.assessed
        data = assessed.context.planning_data()
        clause_text = await self._clause_text(msg)
        options = planning.rank_and_build_options(
            data, msg.response, assessed.delta, msg.safety, msg.outcomes, clause_text
        )
        draft = planning.build_proposal(
            data,
            s.run_id,
            assessed.context.change_order_id,
            assessed.days_at_risk,
            options,
            trace_id=s.trace_id,
            created_at=datetime.now(UTC),
        )
        narrator = s.adapters.narrator
        context = proposal_context(draft)
        results = await asyncio.gather(
            *(narrator.write("narrative", option_facts(o, context), o.narrative) for o in options),
            narrator.write("briefing", briefing_facts(draft), template_briefing(draft)),
        )
        narratives, briefing = results[:-1], results[-1]
        options = [o.model_copy(update={"narrative": n.text}) for o, n in zip(options, narratives, strict=True)]
        proposal: Proposal = draft.model_copy(
            update={"options": options, "base_schedule_version": assessed.context.schedule_version}
        )
        for option, narration in zip(options, narratives, strict=True):
            s.message(
                AGENT,
                self._option_title(option),
                option.narrative,
                kind="narrative",
                evidence=option.evidence,
                data=narration.event_data(),
            )
        await s.upsert("proposals", proposal.dump())
        await s.update_run(proposal_id=proposal.proposal_id)
        s.emit(
            "options.ready",
            AGENT,
            f"{len(options)} ranked recovery options for {assessed.context.change_order_id}",
            "; ".join(self._option_title(o) for o in options),
            level="success",
            evidence=options[0].evidence if options else [],
            data={
                "proposalId": proposal.proposal_id,
                "options": [
                    {
                        "optionId": o.option_id,
                        "rank": o.rank,
                        "strategy": o.strategy,
                        "daysRecovered": o.days_recovered,
                        "lateDays": o.late_days,
                        "addedCostUsd": o.added_cost_usd,
                        "dockAdherence": o.dock_adherence,
                        "scoreUsd": o.score_usd,
                    }
                    for o in options
                ],
            },
        )
        s.message(AGENT, "Decision briefing", briefing.text, kind="briefing", data=briefing.event_data())
        await ctx.send_message(
            ProposalReady(
                run_id=s.run_id,
                proposal_id=proposal.proposal_id,
                option_ids=[o.option_id for o in options],
                days_at_risk=assessed.days_at_risk,
                change_order_id=assessed.context.change_order_id,
                hull_id=assessed.context.hull_id,
            )
        )

    @staticmethod
    def _option_title(option: RankedOption) -> str:
        return (
            f"{option.option_id} {option.title}: {option.days_recovered} d recovered, "
            f"{option.late_days} late days, {usd(option.added_cost_usd)}"
        )
