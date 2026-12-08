"""Environment-driven settings shared by every service (Specification/06-interfaces.md, section 9).

Three switches select the runtime mode (NFR-07, ADR-11):

* ``LLM_MODE``: ``offline`` (template narration, heuristic screening) or ``online`` (Foundry models,
  Prompt Shields).
* ``DATA_BACKEND``: ``local`` (JSON files + SQLite) or ``azure`` (Cosmos DB, Blob Storage, AI Search, SQL).
* ``AUTH_MODE``: ``entra`` (validate Microsoft Entra tokens) or ``dev`` (fixed local principal). ``dev`` is
  refused unless ``DATA_BACKEND=local``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _default_data_dir() -> Path:
    # In containers the data folder is copied to /app/data; in the repo it is <root>/data.
    for candidate in (
        Path(_env("SHIPYARD_DATA_DIR")) if _env("SHIPYARD_DATA_DIR") else None,
        Path("/app/data"),
        REPO_ROOT / "data",
    ):
        if candidate and candidate.is_dir():
            return candidate
    return REPO_ROOT / "data"


@dataclass(frozen=True)
class Settings:
    llm_mode: str = "offline"
    data_backend: str = "local"
    data_dir: Path = field(default_factory=_default_data_dir)
    local_state_dir: Path = field(default_factory=lambda: REPO_ROOT / ".local" / "state")
    auth_mode: str = "entra"
    tenant_id: str = ""
    azure_client_id: str = ""
    cosmos_endpoint: str = ""
    cosmos_database: str = "shipyard"
    search_endpoint: str = ""
    search_index: str = "shipyard-knowledge"
    foundry_project_endpoint: str = ""
    openai_endpoint: str = ""
    small_model_deployment: str = "small"
    reasoning_model_deployment: str = "reasoning"
    llm_timeout_seconds: float = 20.0
    content_safety_endpoint: str = ""
    appinsights_connection_string: str = ""
    design_agent_url: str = ""
    design_agent_audience: str = ""
    partner_gateway_url: str = ""
    key_vault_uri: str = ""
    solver_url: str = ""
    yard_tools_mcp_url: str = ""
    yard_tools_audience: str = ""
    commit_api_url: str = ""
    api_audience: str = ""
    api_client_id: str = ""
    ui_client_id: str = ""
    api_app_id_uri: str = ""
    ui_app_id_uri: str = ""
    orchestrator_url: str = ""
    public_base_url: str = ""
    enclave_blob_endpoint: str = ""
    sql_server: str = ""
    sql_database: str = "shipyard-ledger"
    allowed_client_ids: tuple[str, ...] = ()
    agent_client_ids: dict[str, str] = field(default_factory=dict)

    @property
    def offline(self) -> bool:
        return self.llm_mode != "online"

    @property
    def local_data(self) -> bool:
        return self.data_backend != "azure"

    @property
    def dev_auth(self) -> bool:
        return self.auth_mode == "dev"

    @property
    def audiences(self) -> list[str]:
        """Accepted ``aud`` values for this service's API (``API_AUDIENCE``, comma-separated)."""
        return [a.strip() for a in self.api_audience.split(",") if a.strip()]

    def validate(self) -> Settings:
        if self.llm_mode not in ("offline", "online"):
            raise ValueError(f"LLM_MODE must be offline or online, not {self.llm_mode!r}")
        if self.data_backend not in ("local", "azure"):
            raise ValueError(f"DATA_BACKEND must be local or azure, not {self.data_backend!r}")
        if self.auth_mode not in ("entra", "dev"):
            raise ValueError(f"AUTH_MODE must be entra or dev, not {self.auth_mode!r}")
        if self.dev_auth and not self.local_data:
            raise ValueError("AUTH_MODE=dev is only allowed with DATA_BACKEND=local")
        return self

    @property
    def seed_dir(self) -> Path:
        return self.data_dir / "seed"

    @property
    def knowledge_dir(self) -> Path:
        return self.data_dir / "knowledge"

    @property
    def enclave_dir(self) -> Path:
        return self.data_dir / "enclave"

    @property
    def ledger_db_path(self) -> Path:
        """SQLite ledger used when ``DATA_BACKEND=local``."""
        return self.local_state_dir / "ledger.db"

    @classmethod
    def from_env(cls) -> Settings:
        agents = ("ORCHESTRATOR", "RISK", "NEGOTIATION", "SAFETY", "SCHEDULE")
        state_dir = _env("LOCAL_STATE_DIR")
        return cls(
            llm_mode=_env("LLM_MODE", "offline").lower(),
            data_backend=_env("DATA_BACKEND", "local").lower(),
            auth_mode=_env("AUTH_MODE", "entra").lower(),
            local_state_dir=Path(state_dir) if state_dir else REPO_ROOT / ".local" / "state",
            tenant_id=_env("AZURE_TENANT_ID"),
            azure_client_id=_env("AZURE_CLIENT_ID"),
            cosmos_endpoint=_env("COSMOS_ENDPOINT"),
            cosmos_database=_env("COSMOS_DATABASE", "shipyard"),
            search_endpoint=_env("SEARCH_ENDPOINT"),
            search_index=_env("SEARCH_INDEX", "shipyard-knowledge"),
            foundry_project_endpoint=_env("FOUNDRY_PROJECT_ENDPOINT"),
            openai_endpoint=_env("AZURE_OPENAI_ENDPOINT"),
            small_model_deployment=_env("SMALL_MODEL_DEPLOYMENT", "small"),
            reasoning_model_deployment=_env("REASONING_MODEL_DEPLOYMENT", "reasoning"),
            llm_timeout_seconds=float(_env("LLM_TIMEOUT_SECONDS", "20")),
            content_safety_endpoint=_env("CONTENT_SAFETY_ENDPOINT"),
            appinsights_connection_string=_env("APPLICATIONINSIGHTS_CONNECTION_STRING"),
            design_agent_url=_env("DESIGN_AGENT_URL"),
            design_agent_audience=_env("DESIGN_AGENT_AUDIENCE"),
            partner_gateway_url=_env("PARTNER_GATEWAY_URL"),
            key_vault_uri=_env("KEY_VAULT_URI"),
            solver_url=_env("SOLVER_URL"),
            yard_tools_mcp_url=_env("YARD_TOOLS_MCP_URL"),
            yard_tools_audience=_env("YARD_TOOLS_AUDIENCE"),
            commit_api_url=_env("COMMIT_API_URL"),
            api_audience=_env("API_AUDIENCE"),
            api_client_id=_env("API_CLIENT_ID"),
            ui_client_id=_env("UI_CLIENT_ID"),
            api_app_id_uri=_env("API_APP_ID_URI"),
            ui_app_id_uri=_env("UI_APP_ID_URI"),
            orchestrator_url=_env("ORCHESTRATOR_URL"),
            public_base_url=_env("PUBLIC_BASE_URL"),
            enclave_blob_endpoint=_env("ENCLAVE_BLOB_ENDPOINT"),
            sql_server=_env("SQL_SERVER"),
            sql_database=_env("SQL_DATABASE", "shipyard-ledger"),
            allowed_client_ids=tuple(c.strip() for c in _env("ALLOWED_CLIENT_IDS").split(",") if c.strip()),
            agent_client_ids={a.lower(): _env(f"{a}_CLIENT_ID") for a in agents if _env(f"{a}_CLIENT_ID")},
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env().validate()


def credential(agent: str | None = None, *, aio: bool = False) -> Any:
    """Token credential for an agent identity (SEC-02).

    In Azure each agent has its own user-assigned managed identity whose client ID is passed as
    ``<AGENT>_CLIENT_ID``; services with one identity use ``AZURE_CLIENT_ID``. Locally the developer
    identity is used through ``DefaultAzureCredential``.
    """
    settings = get_settings()
    client_id = settings.agent_client_ids.get(agent or "", "") or settings.azure_client_id
    if aio:
        from azure.identity.aio import DefaultAzureCredential as AioDefault
        from azure.identity.aio import ManagedIdentityCredential as AioManaged

        return AioManaged(client_id=client_id) if client_id else AioDefault()
    from azure.identity import DefaultAzureCredential, ManagedIdentityCredential

    return ManagedIdentityCredential(client_id=client_id) if client_id else DefaultAzureCredential()
