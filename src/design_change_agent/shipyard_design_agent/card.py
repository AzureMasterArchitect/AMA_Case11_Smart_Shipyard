"""Agent card of the Design-Change Impact Agent (06 §8.2), rendered by a2a-sdk 1.3 for protocol 1.0."""

from __future__ import annotations

from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentProvider,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from shipyard_common.config import Settings

from .a2a_support import JSON_MEDIA_TYPE

DEFAULT_PORT = 8081
AGENT_NAME = "design-change-impact-agent"
AGENT_DESCRIPTION = (
    "Derives the impact delta of a design change order inside the client enclave. "
    "Only activity IDs, duration deltas and dock needs leave the enclave."
)
PROVIDER_ORGANIZATION = "Smart Shipyard demo (synthetic)"
PROVIDER_URL = "https://github.com/Yuichi-Ikeda/AMA_Case11_Smart_Shipyard"
IMPACT_ROLE = "Impact.Read"
SECURITY_SCHEME = "entra"
# Shown when no identifier URI is configured (local runs); in Azure the card names the real one.
DEFAULT_APP_ID_URI = "api://shipyard-enclave"


def public_base_url(settings: Settings) -> str:
    return settings.public_base_url.rstrip("/") or f"http://127.0.0.1:{DEFAULT_PORT}"


def app_id_uri(settings: Settings) -> str:
    """The enclave application's identifier URI: the ``api://`` entry of ``API_AUDIENCE``."""
    return next((a for a in settings.audiences if a.startswith("api://")), DEFAULT_APP_ID_URI)


def agent_card(settings: Settings) -> AgentCard:
    return AgentCard(
        name=AGENT_NAME,
        description=AGENT_DESCRIPTION,
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(url=f"{public_base_url(settings)}/", protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        provider=AgentProvider(organization=PROVIDER_ORGANIZATION, url=PROVIDER_URL),
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        security_schemes={
            SECURITY_SCHEME: SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(
                    scheme="Bearer",
                    bearer_format="JWT",
                    description=f"Microsoft Entra token for {app_id_uri(settings)} with app role {IMPACT_ROLE}",
                )
            )
        },
        security_requirements=[SecurityRequirement(schemes={SECURITY_SCHEME: StringList()})],
        default_input_modes=[JSON_MEDIA_TYPE],
        default_output_modes=[JSON_MEDIA_TYPE],
        skills=[
            AgentSkill(
                id="impact-delta",
                name="Impact delta",
                description="Returns the ImpactDelta for a change order and hull.",
                tags=["design-change", "impact"],
                input_modes=[JSON_MEDIA_TYPE],
                output_modes=[JSON_MEDIA_TYPE],
            )
        ],
    )
