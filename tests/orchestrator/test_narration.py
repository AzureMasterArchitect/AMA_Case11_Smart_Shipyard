"""Narration: models write prose, code writes numbers (ADR-01, 07 section 8).

Covers: FR-16, NFR-02 (VAL-U11).
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest
from shipyard_common.config import Settings
from shipyard_orchestrator.clients.tokens import close_credentials
from shipyard_orchestrator.narration import Narration, Narrator, check_output, template_summary

FACTS: dict[str, Any] = {
    "outcome": "committed",
    "changeOrderId": "CO-117",
    "hullId": "H-2601",
    "optionId": "OPT-1",
    "optionTitle": "Resequence + targeted overtime",
    "scheduleVersion": 2,
    "lateDays": 3,
    "projectedDeliveryDate": "2027-01-06",
    "hullStatus": "amber",
    "addedCostDisplay": "USD 336,000",
}
TEMPLATE = template_summary(FACTS)


class FakeAgent:
    def __init__(self, text: str = "", error: BaseException | None = None, delay: float = 0.0) -> None:
        self.text, self.error, self.delay = text, error, delay

    async def run(self, message: str) -> Any:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return SimpleNamespace(text=self.text, usage_details={"input_token_count": 412, "output_token_count": 57})


def online(settings: Settings, agent: FakeAgent) -> Narrator:
    narrator = Narrator(dataclasses.replace(settings, llm_mode="online", llm_timeout_seconds=0.2))
    narrator._agents["summary"] = agent
    return narrator


def test_numbers_check() -> None:
    """Covers: NFR-02 (VAL-U08)."""
    assert check_output(TEMPLATE, FACTS, 600) is None
    assert check_output("OPT-1 costs USD 336,000 and ends on 2027-01-06.", FACTS, 600) is None
    assert check_output("OPT-1 costs USD 340,000.", FACTS, 600) == "unknown_number:340,000"
    assert check_output("Three late days, about 5% more.", FACTS, 600) == "unknown_number:5"
    assert check_output("x" * 601, FACTS, 600) == "too_long"
    assert check_output("   ", FACTS, 600) == "empty"


async def test_offline_uses_the_template_without_usage(settings: Settings) -> None:
    """Covers: NFR-02, NFR-07 (VAL-U08)."""
    narration = await Narrator(settings).write("summary", FACTS, TEMPLATE)
    assert narration == Narration(TEMPLATE)
    assert narration.event_data() == {}


async def test_online_text_that_passes_the_check_is_used(settings: Settings) -> None:
    """Covers: NFR-02 (VAL-U08)."""
    text = "H-2601 moves to schedule version 2 with OPT-1; delivery 2027-01-06 with 3 late days."
    narration = await online(settings, FakeAgent(text)).write("summary", FACTS, TEMPLATE)
    assert (narration.text, narration.fallback_reason) == (text, None)
    assert narration.event_data() == {"usage": {"deployment": "small", "inputTokens": 412, "outputTokens": 57}}


@pytest.mark.parametrize(
    ("agent", "reason"),
    [
        (FakeAgent("Delivery slips by 4 days."), "unknown_number:4"),
        (FakeAgent(error=RuntimeError("content filter")), "error"),
        (FakeAgent("late", delay=1.0), "timeout"),
    ],
)
async def test_online_falls_back_to_the_template(settings: Settings, agent: FakeAgent, reason: str) -> None:
    """Covers: NFR-02, NFR-03 (VAL-U08)."""
    narration = await online(settings, agent).write("summary", FACTS, TEMPLATE)
    assert (narration.text, narration.fallback_reason) == (TEMPLATE, reason)
    assert narration.event_data()["fallbackReason"] == reason


async def test_online_client_uses_the_v1_api_next_to_azure_openai_endpoint(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every Azure container has ``AZURE_OPENAI_ENDPOINT``; building the client must not clash with it.

    The client authenticates with an Entra token provider, never an API key.

    Covers: SEC-01, NFR-02 (VAL-U08).
    """
    endpoint = "https://example.openai.azure.com/"
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", endpoint)
    narrator = Narrator(dataclasses.replace(settings, llm_mode="online", openai_endpoint=endpoint))
    try:
        agent = narrator._agent("briefing")
        assert str(agent.client.client.base_url) == "https://example.openai.azure.com/openai/v1/"
        assert agent.client.client._api_key_provider is not None, "Entra token provider, not an API key"
        assert agent.client.model == settings.reasoning_model_deployment
    finally:
        await narrator.close()
        await close_credentials()
