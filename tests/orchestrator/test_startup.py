"""Orchestrator start-up with ``DATA_BACKEND=azure`` before Cosmos DB accepts its managed identity.

Right after ``azd provision`` the Cosmos DB data-plane role assignments can still be propagating. The Orchestrator
must start, answer ``/healthz`` and return structured errors meanwhile instead of failing its start-up.

Covers: DEP-01, NFR-04 (VAL-C01).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from shipyard_common import telemetry
from shipyard_common.config import get_settings
from shipyard_orchestrator.app import create_app

from tests.orchestrator.support import DATA_DIR, REMOTE_VARIABLES


class RejectingCosmosClient:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("Request blocked by Auth: the role assignment is not effective yet")


@pytest.fixture
def azure_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in (*REMOTE_VARIABLES, "APPLICATIONINSIGHTS_CONNECTION_STRING"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_BACKEND", "azure")
    monkeypatch.setenv("AUTH_MODE", "entra")
    monkeypatch.setenv("LLM_MODE", "offline")
    monkeypatch.setenv("COSMOS_ENDPOINT", "https://cosmos-test.documents.azure.com:443/")
    monkeypatch.setenv("COSMOS_DATABASE", "shipyard")
    monkeypatch.setenv("LOCAL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SHIPYARD_DATA_DIR", str(DATA_DIR))
    monkeypatch.setattr("azure.cosmos.CosmosClient", RejectingCosmosClient)
    monkeypatch.setattr(telemetry, "_configured", True)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.usefixtures("azure_backend")
def test_starts_before_cosmos_accepts_the_identity() -> None:
    """The lifespan (with the start-up warm-up) completes; data requests fail with a structured error.

    Covers: DEP-01, NFR-04 (VAL-C01).
    """
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        response = client.get("/yard", params={"hullId": "H-2601"})
        assert response.status_code >= 500
        assert response.json()["error"] in ("UPSTREAM_ERROR", "INTERNAL")
        assert client.get("/healthz").status_code == 200
