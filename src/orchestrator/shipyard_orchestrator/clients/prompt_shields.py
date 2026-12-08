"""Azure AI Content Safety Prompt Shields client (FR-19, Specification/07-agents.md section 5.3)."""

from __future__ import annotations

from typing import Any

import httpx
from shipyard_common.contracts import ScreeningResult

API_VERSION = "2024-09-01"
SCOPE = "https://cognitiveservices.azure.com/.default"
TIMEOUT_SECONDS = 5.0


async def shield_document(
    endpoint: str, credential: Any, text: str, timeout_s: float = TIMEOUT_SECONDS
) -> ScreeningResult:
    """Screens partner text as a document. Raises on any transport or HTTP error (the caller falls back)."""
    token = await credential.get_token(SCOPE)
    async with httpx.AsyncClient(timeout=timeout_s) as http:
        response = await http.post(
            f"{endpoint.rstrip('/')}/contentsafety/text:shieldPrompt",
            params={"api-version": API_VERSION},
            json={"userPrompt": "Partner reply for review.", "documents": [text]},
            headers={"Authorization": f"Bearer {token.token}"},
        )
        response.raise_for_status()
        body = response.json()
    attack = any(bool(d.get("attackDetected")) for d in body.get("documentsAnalysis", []))
    return ScreeningResult(
        flagged=attack,
        method="prompt_shields",
        reasons=["prompt-shields:document-attack"] if attack else [],
    )
