"""Fixtures for the control-tower UI tests: fake downstream services, test tokens and a TestClient factory."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from shipyard_common.config import get_settings
from shipyard_ui.app import create_app

from tests.ui.support import Backend, FakeObo, Tokens, dev_settings, entra_settings


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    """``get_settings()`` is cached; tests that change environment variables must see fresh values."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def tokens() -> Tokens:
    return Tokens()


@pytest.fixture
def backend() -> Backend:
    return Backend()


@pytest.fixture
def obo() -> FakeObo:
    return FakeObo()


@pytest.fixture
def sleeps() -> list[float]:
    """Delays requested by the decision retry loop (the fake sleep returns at once)."""
    return []


@pytest.fixture
def make_client(
    backend: Backend, obo: FakeObo, tokens: Tokens, sleeps: list[float]
) -> Iterator[Callable[..., TestClient]]:
    """``make_client("dev" | "entra", **settings_overrides)`` -> a started TestClient wired to the fakes."""
    clients: list[TestClient] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def make(mode: str = "dev", **overrides: Any) -> TestClient:
        settings = dev_settings(**overrides) if mode == "dev" else entra_settings(**overrides)
        app = create_app(
            settings,
            orchestrator_transport=backend.orchestrator.transport,
            commit_transport=backend.commit.transport,
            obo=obo,
            token_validator=tokens.validator(),
            sleep=fake_sleep,
        )
        client = TestClient(app, raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def dev_client(make_client: Callable[..., TestClient]) -> TestClient:
    return make_client("dev")


@pytest.fixture
def entra_client(make_client: Callable[..., TestClient]) -> TestClient:
    return make_client("entra")
