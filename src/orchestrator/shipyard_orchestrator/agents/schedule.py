"""Yard Schedule Agent (FR-08): builds the solver request and calls the CP-SAT solver.

Specification/07-agents.md section 7. The solver is deterministic; the agent only assembles constraints.
"""

from __future__ import annotations

import time
from collections import Counter

from agent_framework import WorkflowContext, handler
from pydantic import ValidationError
from shipyard_common import offers, planning
from shipyard_common.contracts import EvidenceItem, SolverResponse

from ..messages import NegotiationDone, RunFailure, SafetyDone, SolvedOptions
from . import ServiceExecutor

AGENT = "schedule-agent"


class Schedule(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("schedule", services)

    @handler
    async def run(self, msgs: list[NegotiationDone | SafetyDone], ctx: WorkflowContext[SolvedOptions]) -> None:
        s = self.services
        negotiated = next(m for m in msgs if isinstance(m, NegotiationDone))
        checked = next(m for m in msgs if isinstance(m, SafetyDone))
        await s.change_stage("ranked_recovery")
        assessed = negotiated.assessed
        data = assessed.context.planning_data(permits=checked.permits)
        projection = assessed.projected()
        terms = [offers.partner_terms(o, data.plan_start) for o in negotiated.outcomes]
        request = planning.solver_request(data, assessed.delta, projection, checked.safety, terms, s.run_id)
        started = time.perf_counter()
        raw = await s.adapters.solver.solve(request)
        elapsed = int((time.perf_counter() - started) * 1000)
        try:
            response = SolverResponse.model_validate(raw)
        except ValidationError as exc:
            raise RunFailure(
                "CONTRACT_VIOLATION", f"solver response failed validation ({exc.error_count()} errors)"
            ) from exc
        if response.run_id != s.run_id or response.hull_id != assessed.context.hull_id:
            raise RunFailure("CONTRACT_VIOLATION", "solver response is for a different run or hull")
        feasible = [o for o in response.options if o.feasible]
        if not feasible:
            raise RunFailure("NO_FEASIBLE_OPTION", "the solver found no feasible recovery option")
        statuses = Counter(o.stats.status for o in response.options)
        status_text = ", ".join(f"{status} ×{count}" for status, count in sorted(statuses.items()))
        lines = [
            f"{o.strategy}: {o.stats.status}"
            + (
                f", finish day {o.projected_finish_day}, {o.late_days} late days, "
                f"{o.days_recovered} days recovered, deterministic time {o.stats.deterministic_time:g} s"
                if o.feasible
                else ""
            )
            for o in response.options
        ]
        s.message(
            AGENT,
            f"CP-SAT: {len(feasible)} feasible option{'s' if len(feasible) != 1 else ''}, {status_text}, {elapsed} ms",
            "; ".join(lines) + f". Partner terms: {len(terms)}; hot-work holds: {len(checked.safety.holds)}.",
            evidence=[
                EvidenceItem(
                    kind="solver",
                    ref=f"cp-sat:{o.strategy}",
                    summary=f"{o.stats.status}, objective {o.stats.objective}",
                    source="solver",
                )
                for o in response.options
            ],
        )
        await ctx.send_message(
            SolvedOptions(assessed=assessed, outcomes=negotiated.outcomes, safety=checked.safety, response=response)
        )
