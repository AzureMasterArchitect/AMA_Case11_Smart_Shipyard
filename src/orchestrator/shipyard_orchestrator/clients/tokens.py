"""Microsoft Entra tokens per agent identity (SEC-02).

Each agent identity (``orchestrator``, ``risk``, ``negotiation``, ``safety``, ``schedule``) has its own
credential, so every downstream call is made with the identity of the agent that makes it.
"""

from __future__ import annotations

from typing import Any

from shipyard_common.config import credential

_credentials: dict[str, Any] = {}


def scope_for(audience: str) -> str:
    """``api://shipyard-x-abc`` -> ``api://shipyard-x-abc/.default``."""
    audience = audience.strip().rstrip("/")
    return audience if audience.endswith("/.default") else audience + "/.default"


def agent_credential(identity: str) -> Any:
    if identity not in _credentials:
        _credentials[identity] = credential(identity, aio=True)
    return _credentials[identity]


async def bearer_headers(audience: str, identity: str) -> dict[str, str]:
    """``Authorization`` header for ``audience``; empty when no audience is configured (local mode)."""
    if not audience:
        return {}
    token = await agent_credential(identity).get_token(scope_for(audience))
    return {"Authorization": f"Bearer {token.token}"}


async def close_credentials() -> None:
    for cred in list(_credentials.values()):
        close = getattr(cred, "close", None)
        if close is not None:
            try:
                await close()
            except Exception:  # noqa: BLE001, S110 - best effort on shutdown
                pass
    _credentials.clear()
