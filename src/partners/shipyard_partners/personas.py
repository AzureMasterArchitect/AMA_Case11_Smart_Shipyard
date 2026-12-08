"""Partner personas: agent cards and the scripted A2A executor (06 §8.3, FR-06)."""

from __future__ import annotations

import logging

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentProvider, AgentSkill, Message
from a2a.utils.errors import UnsupportedOperationError
from pydantic import ValidationError
from shipyard_common import partners
from shipyard_common.contracts import WorkPackageRequest

from .a2a_support import JSON_MEDIA_TYPE, agent_message, invalid_params, single_data_part

PROVIDER_ORGANIZATION = "Smart Shipyard demo (synthetic)"
PROVIDER_URL = "https://github.com/Yuichi-Ikeda/AMA_Case11_Smart_Shipyard"
log = logging.getLogger("shipyard.partners")


def card_name(partner_key: str) -> str:
    return f"partner-{partner_key}"


def persona_card(partner_key: str, public_base_url: str) -> AgentCard:
    """Agent card of one persona; its JSON-RPC URL is ``<PUBLIC_BASE_URL>/<persona>/`` (APIM rewrites it)."""
    persona = partners.PERSONAS[partner_key]
    return AgentCard(
        name=card_name(partner_key),
        description=(
            f"Mock subcontractor agent of {persona.display_name}, {persona.subcontractor_id}. "
            "Answers work-package replan requests with a scripted, deterministic offer."
        ),
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(
                url=f"{public_base_url.rstrip('/')}/{partner_key}/",
                protocol_binding="JSONRPC",
                protocol_version="1.0",
            )
        ],
        provider=AgentProvider(organization=PROVIDER_ORGANIZATION, url=PROVIDER_URL),
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=[JSON_MEDIA_TYPE],
        default_output_modes=[JSON_MEDIA_TYPE],
        skills=[
            AgentSkill(
                id="work-package-offer",
                name="Work-package offer",
                description="Returns a PartnerOffer (ACCEPT, COUNTER or DECLINE) for a WorkPackageRequest.",
                tags=["subcontracting", "replan"],
                input_modes=[JSON_MEDIA_TYPE],
                output_modes=[JSON_MEDIA_TYPE],
            )
        ],
    )


def work_package_request(message: Message | None) -> WorkPackageRequest:
    """The request's single data part as ``WorkPackageRequest`` (unknown fields rejected), else JSON-RPC -32602."""
    data = single_data_part(message)
    try:
        return WorkPackageRequest.model_validate(data)
    except ValidationError as exc:
        raise invalid_params("WorkPackageRequest", exc) from None


class PartnerExecutor(AgentExecutor):
    """Validates the single data part as ``WorkPackageRequest`` and replies with the persona's ``PartnerOffer``."""

    def __init__(self, partner_key: str) -> None:
        if partner_key not in partners.PERSONAS:
            raise ValueError(f"Unknown partner persona {partner_key!r}")
        self.partner_key = partner_key

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        request = work_package_request(context.message)
        offer = partners.reply(self.partner_key, request)
        log.info(
            "Partner %s answered %s with %s (%+.1f %%)",
            offer.subcontractor_id,
            offer.wp_id,
            offer.decision,
            offer.price_delta_pct,
        )
        await event_queue.enqueue_event(agent_message(offer.dump()))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise UnsupportedOperationError(message="Replies are immediate; there is nothing to cancel")
