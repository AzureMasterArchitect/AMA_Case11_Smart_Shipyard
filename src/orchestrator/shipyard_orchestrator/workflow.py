"""The ``shipyard-replan`` workflow graph and the checkpoint allow-list (Specification/07-agents.md section 2).

```
intake -> impact -> risk_initial -+-> negotiation -+-> schedule -> risk_rank -> planner_gate -> finalize
                                  +-> safety ------+
                                  +-> finalize (days at risk = 0)
```
"""

from __future__ import annotations

import dataclasses
import inspect
from functools import cache
from typing import Any

from agent_framework import Workflow, WorkflowBuilder
from pydantic import BaseModel

from . import WORKFLOW_NAME
from .agents.negotiation import Negotiation
from .agents.risk import RiskInitial, RiskRank
from .agents.safety import Safety
from .agents.schedule import Schedule
from .executors import Finalize, Impact, Intake, PlannerGate
from .messages import RiskAssessed
from .services import RunServices


@cache
def allowed_checkpoint_types() -> tuple[str, ...]:
    """``module:qualname`` of every Pydantic contract and every message dataclass (restricted unpickler)."""
    from shipyard_common import contracts

    from . import messages

    names = {
        f"{obj.__module__}:{obj.__qualname__}"
        for _, obj in inspect.getmembers(contracts, inspect.isclass)
        if issubclass(obj, BaseModel) and obj.__module__ == contracts.__name__
    }
    names |= {
        f"{obj.__module__}:{obj.__qualname__}"
        for _, obj in inspect.getmembers(messages, inspect.isclass)
        if dataclasses.is_dataclass(obj) and obj.__module__ == messages.__name__
    }
    return tuple(sorted(names))


def select_after_risk(message: Any, executor_ids: list[str]) -> list[str]:
    """No recovery needed (FR-22) goes straight to ``finalize``; otherwise fan out to negotiation and safety."""
    if isinstance(message, RiskAssessed) and message.days_at_risk == 0:
        return ["finalize"]
    return ["negotiation", "safety"]


def build_workflow(services: RunServices, storage: Any) -> Workflow:
    """Builds a fresh workflow instance with per-run executors (services are never checkpointed)."""
    intake = Intake(services)
    impact = Impact(services)
    risk_initial = RiskInitial(services)
    negotiation = Negotiation(services)
    safety = Safety(services)
    schedule = Schedule(services)
    risk_rank = RiskRank(services)
    planner_gate = PlannerGate(services)
    finalize = Finalize(services)
    builder = WorkflowBuilder(name=WORKFLOW_NAME, start_executor=intake, checkpoint_storage=storage)
    builder.add_edge(intake, impact).add_edge(impact, risk_initial)
    builder.add_multi_selection_edge_group(
        risk_initial, [negotiation, safety, finalize], selection_func=select_after_risk
    )
    builder.add_fan_in_edges([negotiation, safety], schedule)
    builder.add_edge(schedule, risk_rank).add_edge(risk_rank, planner_gate).add_edge(planner_gate, finalize)
    return builder.build()
