"""Cosmos DB store with Microsoft Entra authentication, connected on first use.

``CosmosClient`` contacts the account as soon as it is created. Services must start (and answer ``/healthz``) while
the data-plane role assignments created by ``azd provision`` are still propagating, and recover once they apply.

Covers: DEP-01, SEC-01 (VAL-C01, VAL-C02).
"""

from __future__ import annotations

from typing import Any

import pytest
from shipyard_common.store import CosmosStore

ENDPOINT = "https://cosmos-test.documents.azure.com:443/"
HULL = {"id": "H-2601", "hullId": "H-2601", "_rid": "abc", "_etag": "1", "_ts": 1}


class FakeContainer:
    def read_item(self, item: str, partition_key: Any) -> dict[str, Any]:
        assert (item, partition_key) == ("H-2601", "H-2601")
        return dict(HULL)


class FakeDatabase:
    def __init__(self) -> None:
        self.containers: list[str] = []

    def get_container_client(self, name: str) -> FakeContainer:
        self.containers.append(name)
        return FakeContainer()


class FakeCosmosClient:
    created: list[tuple[str, Any]] = []
    databases: list[str] = []
    failures = 0

    def __init__(self, url: str, credential: Any) -> None:
        if FakeCosmosClient.failures:
            FakeCosmosClient.failures -= 1
            raise RuntimeError("Request blocked by Auth: the role assignment is not effective yet")
        FakeCosmosClient.created.append((url, credential))

    def get_database_client(self, name: str) -> FakeDatabase:
        FakeCosmosClient.databases.append(name)
        return FakeDatabase()


@pytest.fixture(autouse=True)
def fake_cosmos(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeCosmosClient.created = []
    FakeCosmosClient.databases = []
    FakeCosmosClient.failures = 0
    monkeypatch.setattr("azure.cosmos.CosmosClient", FakeCosmosClient)


def test_client_is_created_on_first_use_and_reused() -> None:
    """Creating the store does not contact Cosmos DB; the first call creates one Entra-authenticated client.

    Covers: DEP-01, SEC-01 (VAL-C01, VAL-C02).
    """
    token = object()
    cosmos = CosmosStore(ENDPOINT, "shipyard", token_credential=token)
    assert FakeCosmosClient.created == []

    assert cosmos.get("hulls", "H-2601", "H-2601") == {"id": "H-2601", "hullId": "H-2601"}
    assert cosmos.get("hulls", "H-2601", "H-2601") == {"id": "H-2601", "hullId": "H-2601"}
    assert FakeCosmosClient.created == [(ENDPOINT, token)]
    assert FakeCosmosClient.databases == ["shipyard"]


def test_failed_connection_is_retried_on_the_next_call() -> None:
    """A rejected connection (role assignment not yet effective) is not cached; the next call connects.

    Covers: DEP-01 (VAL-C01).
    """
    FakeCosmosClient.failures = 1
    cosmos = CosmosStore(ENDPOINT, "shipyard", token_credential=object())

    with pytest.raises(RuntimeError, match="not effective yet"):
        cosmos.get("hulls", "H-2601", "H-2601")
    assert cosmos.get("hulls", "H-2601", "H-2601") == {"id": "H-2601", "hullId": "H-2601"}
    assert len(FakeCosmosClient.created) == 1


def test_unknown_container_is_rejected_before_connecting() -> None:
    """Only the containers of 05 section 2 can be addressed.

    Covers: SEC-01 (VAL-C02).
    """
    cosmos = CosmosStore(ENDPOINT, "shipyard", token_credential=object())
    with pytest.raises(KeyError, match="Unknown container"):
        cosmos.get("secrets", "x", "x")
    assert FakeCosmosClient.created == []
