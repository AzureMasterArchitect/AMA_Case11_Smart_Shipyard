"""The scenario set in ``evals/scenarios.json``: change orders, planner decisions and expected results."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCENARIO_FILE = Path(__file__).with_name("scenarios.json")

MilestoneStep = str | frozenset[str]


@dataclass(frozen=True)
class Decision:
    decision: str  # APPROVE or REJECT
    option_id: str | None
    comment: str = ""


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    change_order_id: str
    decision: Decision | None
    expect: dict[str, Any]
    milestones: tuple[MilestoneStep, ...]


@dataclass(frozen=True)
class ScenarioSet:
    hull_id: str
    budgets: dict[str, dict[str, float]]
    scenarios: tuple[Scenario, ...]

    def get(self, scenario_id: str) -> Scenario:
        for scenario in self.scenarios:
            if scenario.id == scenario_id:
                return scenario
        known = ", ".join(s.id for s in self.scenarios)
        raise KeyError(f"unknown scenario {scenario_id!r} (known: {known})")

    def select(self, scenario_ids: list[str] | None) -> list[Scenario]:
        return [self.get(i) for i in scenario_ids] if scenario_ids else list(self.scenarios)


def _step(raw: Any) -> MilestoneStep:
    if isinstance(raw, str):
        return raw
    return frozenset(raw["anyOrder"])


def load_scenarios(path: Path = SCENARIO_FILE) -> ScenarioSet:
    document = json.loads(path.read_text(encoding="utf-8"))
    paths = {name: tuple(_step(s) for s in steps) for name, steps in document["paths"].items()}
    scenarios = []
    for raw in document["scenarios"]:
        decision = raw.get("decision")
        scenarios.append(
            Scenario(
                id=raw["id"],
                title=raw["title"],
                change_order_id=raw["changeOrderId"],
                decision=Decision(decision["decision"], decision.get("optionId"), decision.get("comment", ""))
                if decision
                else None,
                expect=raw["expect"],
                milestones=paths[raw["expect"]["path"]],
            )
        )
    ids = [s.id for s in scenarios]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate scenario IDs in {path}")
    return ScenarioSet(hull_id=document["hullId"], budgets=document["budgets"], scenarios=tuple(scenarios))
