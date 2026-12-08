"""Agent executors of the ``shipyard-replan`` workflow (Specification/07-agents.md sections 4-7)."""

from __future__ import annotations

from agent_framework import Executor

from ..services import RunServices


class ServiceExecutor(Executor):
    """An executor that receives the per-run services in its constructor (07 section 2.1)."""

    def __init__(self, executor_id: str, services: RunServices) -> None:
        super().__init__(id=executor_id)
        self.services = services


def usd(value: int | float) -> str:
    return f"USD {value:,.0f}"
