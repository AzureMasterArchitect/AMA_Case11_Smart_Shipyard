"""Orchestrator executors: ``intake``, ``impact``, ``planner_gate`` and ``finalize`` (07 sections 2.3 and 2.6)."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

from agent_framework import WorkflowContext, handler, response_handler
from pydantic import ValidationError
from shipyard_common.contracts import ImpactDelta, ImpactRequest, PlannerDecision, Proposal
from shipyard_common.scheduling import day_to_date

from .agents import ServiceExecutor
from .messages import (
    DecisionMade,
    DecisionRequest,
    ImpactReceived,
    ProposalReady,
    RiskAssessed,
    RunContext,
    RunFailure,
    RunInput,
)
from .narration import template_summary, usd

AGENT = "orchestrator"
IDENTITY = "orchestrator"
DESIGN_AGENT = "design-change-agent"
VERIFY_ATTEMPTS = 3
VERIFY_DELAY_SECONDS = 1.0


def delta_text(delta: ImpactDelta) -> str:
    return ", ".join(f"{i.activity_id} {i.duration_delta_days:+d} d" for i in delta.items) or "no changes"


class Intake(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("intake", services)

    @handler
    async def run(self, msg: RunInput, ctx: WorkflowContext[RunContext]) -> None:
        s = self.services
        schedule = await s.tool(AGENT, IDENTITY, "get_hull_schedule", {"hullId": msg.hull_id})
        packages = await s.tool(AGENT, IDENTITY, "get_work_packages", {"hullId": msg.hull_id})
        if not isinstance(schedule.get("hull"), dict):
            raise RunFailure("UPSTREAM_ERROR", f"get_hull_schedule returned no hull for {msg.hull_id}")
        version = int(schedule.get("scheduleVersion", 1))
        context = RunContext(
            run_id=msg.run_id,
            change_order_id=msg.change_order_id,
            hull_id=msg.hull_id,
            started_by=msg.started_by,
            schedule_version=version,
            documents={
                "hulls": [schedule["hull"]],
                "activities": schedule.get("activities", []),
                "docks": schedule.get("docks", []),
                "workPackages": packages.get("workPackages", []),
                "contracts": packages.get("contracts", []),
                "subcontractors": packages.get("subcontractors", []),
            },
        )
        try:
            data = context.planning_data()
        except (ValidationError, KeyError, StopIteration) as exc:
            raise RunFailure("CONTRACT_VIOLATION", f"yard data for {msg.hull_id} is invalid: {exc}") from exc
        s.message(
            AGENT,
            f"Loaded {msg.hull_id} schedule version {version}: {len(data.activities)} activities, "
            f"{len(data.work_packages)} work packages",
            f"{data.hull.name}; status date {data.hull.status_date}; contractual delivery "
            f"{day_to_date(data.plan_start, data.hull.contractual_delivery_day)}.",
        )
        await ctx.send_message(context)


class Impact(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("impact", services)

    @handler
    async def run(self, msg: RunContext, ctx: WorkflowContext[ImpactReceived]) -> None:
        s = self.services
        client = s.adapters.impact
        payload = ImpactRequest(change_order_id=msg.change_order_id, hull_id=msg.hull_id).dump()
        s.emit(
            "a2a.request",
            AGENT,
            f"A2A SendMessage to {DESIGN_AGENT} for {msg.change_order_id}",
            "Only the change order ID and hull ID are sent; only the impact delta comes back from the enclave.",
            data={"target": DESIGN_AGENT, "url": client.url, "method": "SendMessage", "payload": payload},
        )
        started = time.perf_counter()

        def failed(reason: str) -> None:
            s.emit(
                "a2a.response",
                AGENT,
                f"{DESIGN_AGENT} call failed",
                reason,
                level="warning",
                data={
                    "target": DESIGN_AGENT,
                    "latencyMs": int((time.perf_counter() - started) * 1000),
                    "payload": {},
                    "error": reason,
                },
            )

        try:
            reply = await client.request(payload)
        except RunFailure as exc:
            failed(exc.message)
            raise
        try:
            delta = ImpactDelta.model_validate(reply)
        except ValidationError as exc:
            reason = f"impact delta failed validation ({exc.error_count()} errors)"
            failed(reason)
            raise RunFailure("CONTRACT_VIOLATION", reason) from exc
        known = {a.get("activityId") for a in msg.documents.get("activities", [])}
        unknown = sorted({i.activity_id for i in delta.items} - known)
        if delta.change_order_id != msg.change_order_id or delta.hull_id != msg.hull_id:
            reason = (
                f"impact delta is for {delta.change_order_id}/{delta.hull_id}, not {msg.change_order_id}/{msg.hull_id}"
            )
            failed(reason)
            raise RunFailure("CONTRACT_VIOLATION", reason)
        if unknown:
            reason = f"impact delta references unknown activities: {', '.join(unknown)}"
            failed(reason)
            raise RunFailure("CONTRACT_VIOLATION", reason)
        s.emit(
            "a2a.response",
            AGENT,
            f"Impact delta from {DESIGN_AGENT}: {len(delta.items)} activities",
            delta_text(delta),
            data={
                "target": DESIGN_AGENT,
                "latencyMs": int((time.perf_counter() - started) * 1000),
                "payload": delta.dump(),
            },
        )
        s.message(
            DESIGN_AGENT,
            f"Impact delta: {delta_text(delta)}",
            "Dock needs: " + ", ".join(f"{i.activity_id} {i.dock_need}" for i in delta.items) + ". "
            "Drawings, quantities and the change summary stay in the enclave.",
        )
        await ctx.send_message(ImpactReceived(context=msg, delta=delta))


class PlannerGate(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("planner_gate", services)

    @handler
    async def run(self, msg: ProposalReady, ctx: WorkflowContext[DecisionMade]) -> None:
        await self.services.change_stage("planner_commits")
        ctx.set_state("proposal_ready", msg)
        await ctx.request_info(
            DecisionRequest(run_id=msg.run_id, proposal_id=msg.proposal_id, option_ids=msg.option_ids),
            PlannerDecision,
            request_id=f"decision-{msg.run_id}",
        )

    @response_handler
    async def on_decision(
        self, original_request: DecisionRequest, response: PlannerDecision, ctx: WorkflowContext[DecisionMade]
    ) -> None:
        ready = ctx.get_state("proposal_ready")
        if not isinstance(ready, ProposalReady):
            raise RunFailure("CHECKPOINT_FAILED", "the restored checkpoint has no proposal state")
        await ctx.send_message(DecisionMade(ready=ready, decision=response))


class Finalize(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("finalize", services)

    async def _duration_ms(self) -> int:
        record = await self.services.read_run()
        if record is None:
            return 0
        created = record.created_at if record.created_at.tzinfo else record.created_at.replace(tzinfo=UTC)
        return max(0, int((datetime.now(UTC) - created).total_seconds() * 1000))

    async def _complete(
        self, outcome: str, facts: dict, hull_status: str, days_at_risk: int, late_days: int | None
    ) -> None:
        s = self.services
        await s.change_stage("done")
        narration = await s.adapters.narrator.write("summary", facts, template_summary(facts))
        summary = narration.text
        s.message(AGENT, "Run summary", summary, kind="summary", level="success", data=narration.event_data())
        duration = await self._duration_ms()
        await s.update_run(pending_events=1, status="COMPLETED", hull_status=hull_status, summary=summary, stage="done")
        s.emit(
            "run.completed",
            AGENT,
            f"Run completed: {outcome.replace('_', ' ')}",
            summary,
            level="success",
            data={
                "outcome": outcome,
                "hullStatus": hull_status,
                "daysAtRisk": days_at_risk,
                "lateDays": late_days,
                "durationMs": duration,
                "summary": summary,
            },
        )

    @handler
    async def no_recovery(self, msg: RiskAssessed, ctx: WorkflowContext[None, str]) -> None:
        data = msg.context.planning_data()
        delivery = day_to_date(data.plan_start, int(msg.projection["finishDay"]))
        facts = {
            "outcome": "no_recovery_needed",
            "changeOrderId": msg.context.change_order_id,
            "hullId": msg.context.hull_id,
            "projectedDeliveryDate": delivery.isoformat(),
            "daysAtRisk": 0,
            "hullStatus": "green",
        }
        await self._complete("no_recovery_needed", facts, "green", 0, None)
        await ctx.yield_output("no_recovery_needed")

    async def _verify(self, ready: ProposalReady, expected: str) -> Proposal:
        s = self.services
        status = None
        for attempt in range(VERIFY_ATTEMPTS):
            if attempt:
                await asyncio.sleep(VERIFY_DELAY_SECONDS)
            try:
                doc = await asyncio.to_thread(s.store.get, "proposals", ready.proposal_id, ready.run_id)
            except Exception:  # noqa: BLE001, S112 - retried, then COMMIT_NOT_VERIFIED
                continue
            if doc:
                proposal = Proposal.model_validate({k: v for k, v in doc.items() if not k.startswith("_")})
                status = proposal.status
                if status == expected:
                    return proposal
        raise RunFailure(
            "COMMIT_NOT_VERIFIED",
            f"proposal {ready.proposal_id} status is {status or 'missing'}, expected {expected}",
        )

    @handler
    async def decided(self, msg: DecisionMade, ctx: WorkflowContext[None, str]) -> None:
        s = self.services
        ready, decision = msg.ready, msg.decision
        approve = decision.decision == "APPROVE"
        proposal = await self._verify(ready, "COMMITTED" if approve else "REJECTED")
        facts: dict = {"changeOrderId": ready.change_order_id, "hullId": ready.hull_id}
        if approve:
            option = next((o for o in proposal.options if o.option_id == decision.option_id), None)
            if option is None:
                raise RunFailure("COMMIT_NOT_VERIFIED", f"option {decision.option_id} is not in the proposal")
            schedule = await s.tool(AGENT, IDENTITY, "get_hull_schedule", {"hullId": ready.hull_id})
            version = int(schedule.get("scheduleVersion", 0))
            hull_status = str(schedule.get("hull", {}).get("status", "red"))
            s.emit(
                "commit.completed",
                AGENT,
                f"Committed {option.option_id}: schedule version {version}, hull {hull_status}",
                f"{option.title}: {option.days_recovered} days recovered for {usd(option.added_cost_usd)}, "
                f"{option.late_days} late days, delivery {option.projected_delivery_date}. "
                f"Commit {decision.commit_id}.",
                level="success",
                data={
                    "commitId": decision.commit_id,
                    "scheduleVersion": version,
                    "hullStatus": hull_status,
                    "decision": "APPROVE",
                    "optionId": option.option_id,
                },
            )
            facts |= {
                "outcome": "committed",
                "optionId": option.option_id,
                "optionTitle": option.title,
                "scheduleVersion": version,
                "lateDays": option.late_days,
                "daysRecovered": option.days_recovered,
                "addedCostDisplay": usd(option.added_cost_usd),
                "projectedDeliveryDate": option.projected_delivery_date.isoformat(),
                "hullStatus": hull_status,
            }
            await self._complete("committed", facts, hull_status, ready.days_at_risk, option.late_days)
            await ctx.yield_output("committed")
            return
        version = proposal.base_schedule_version
        s.emit(
            "commit.completed",
            AGENT,
            f"Proposal rejected: schedule version {version} unchanged, hull red",
            f"The planner rejected all options. Commit {decision.commit_id}."
            + (f" Comment: {decision.comment}" if decision.comment else ""),
            level="warning",
            data={
                "commitId": decision.commit_id,
                "scheduleVersion": version,
                "hullStatus": "red",
                "decision": "REJECT",
                "optionId": None,
            },
        )
        facts |= {
            "outcome": "rejected",
            "scheduleVersion": version,
            "daysAtRisk": ready.days_at_risk,
            "hullStatus": "red",
        }
        await self._complete("rejected", facts, "red", ready.days_at_risk, None)
        await ctx.yield_output("rejected")
