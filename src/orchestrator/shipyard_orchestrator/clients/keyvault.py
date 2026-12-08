"""Partner subscription keys from Key Vault (Specification/07-agents.md section 5.2).

The secret ``partner-key-<persona>`` is read once per process with the negotiation identity and cached.
"""

from __future__ import annotations

import asyncio
from typing import Any


class PartnerKeyProvider:
    def __init__(self, vault_uri: str, credential: Any) -> None:
        self.vault_uri = vault_uri
        self._credential = credential
        self._cache: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def get(self, persona: str) -> str:
        if persona in self._cache:
            return self._cache[persona]
        async with self._lock:
            if persona not in self._cache:
                from azure.keyvault.secrets.aio import SecretClient

                async with SecretClient(vault_url=self.vault_uri, credential=self._credential) as client:
                    secret = await client.get_secret(f"partner-key-{persona}")
                self._cache[persona] = secret.value or ""
        return self._cache[persona]
