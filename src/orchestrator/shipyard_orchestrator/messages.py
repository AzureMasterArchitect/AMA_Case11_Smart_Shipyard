"""Workflow messages (Specification/07-agents.md section 2.2).

Messages are frozen dataclasses whose fields are JSON-native values or Pydantic contracts, because
checkpoints pickle them and restore them with a restricted unpickler (see ``workflow.allowed_checkpoint_types``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from shipyard_common.contracts import (
    ImpactDelta,
    NegotiationOutcome,
    PlannerDecision,
    SafetyAssessment,
    SolverResponse,
)
from shipyard_common.planning import PlanningData
from shipyard_common.scheduling import ProjectedActivity, Projection

PLANNING_KEYS = ("hulls", "activities", "docks", "contracts", "workPackages", "permits", "welders", "subcontractors")


class RunFailure(Exception):
    """A known, unrecoverable run failure (Specification/07-agents.md section 2.8)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RunInput:
    run_id: str
    change_order_id: str
    hull_id: str
    started_by: str | None = None


@dataclass(frozen=True)
class RunContext:
    run_id: str
    change_order_id: str
    hull_id: str
    started_by: str | None
    schedule_version: int
    documents: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def with_documents(self, **extra: list[dict[str, Any]]) -> RunContext:
        return RunContext(
            run_id=self.run_id,
            change_order_id=self.change_order_id,
            hull_id=self.hull_id,
            started_by=self.started_by,
            schedule_version=self.schedule_version,
            documents={**self.documents, **extra},
        )

    def planning_data(self, **extra: list[dict[str, Any]]) -> PlanningData:
        """Rebuilds ``PlanningData`` from the seed-shaped documents (missing collections are empty)."""
        docs: dict[str, list[dict[str, Any]]] = {key: [] for key in PLANNING_KEYS}
        docs.update(self.documents)
        docs.update(extra)
        return PlanningData.from_documents(docs, self.hull_id)


@dataclass(frozen=True)
class ImpactReceived:
    context: RunContext
    delta: ImpactDelta


@dataclass(frozen=True)
class RiskAssessed:
    context: RunContext
    delta: ImpactDelta
    days_at_risk: int
    projection: dict[str, Any]
    hull_status: str

    def projected(self) -> Projection:
        return projection_from_dict(self.projection)


@dataclass(frozen=True)
class NegotiationDone:
    assessed: RiskAssessed
    outcomes: list[NegotiationOutcome]


@dataclass(frozen=True)
class SafetyDone:
    assessed: RiskAssessed
    permits: list[dict[str, Any]]
    safety: SafetyAssessment


@dataclass(frozen=True)
class SolvedOptions:
    assessed: RiskAssessed
    outcomes: list[NegotiationOutcome]
    safety: SafetyAssessment
    response: SolverResponse


@dataclass(frozen=True)
class ProposalReady:
    run_id: str
    proposal_id: str
    option_ids: list[str]
    days_at_risk: int
    change_order_id: str
    hull_id: str


@dataclass(frozen=True)
class DecisionRequest:
    run_id: str
    proposal_id: str
    option_ids: list[str]


@dataclass(frozen=True)
class DecisionMade:
    ready: ProposalReady
    decision: PlannerDecision


def projection_to_dict(projection: Projection) -> dict[str, Any]:
    """JSON-native form of a projection: ``activities`` maps an activity ID to ``[startDay, finishDay)``."""
    return {
        "finishDay": projection.finish_day,
        "floatOutDay": projection.float_out_day,
        "lateDays": projection.late_days,
        "activities": {k: [v.start_day, v.finish_day] for k, v in sorted(projection.activities.items())},
    }


def projection_from_dict(value: dict[str, Any]) -> Projection:
    return Projection(
        activities={k: ProjectedActivity(k, int(s), int(f)) for k, (s, f) in value["activities"].items()},
        finish_day=int(value["finishDay"]),
        late_days=int(value["lateDays"]),
        float_out_day=int(value["floatOutDay"]),
    )
