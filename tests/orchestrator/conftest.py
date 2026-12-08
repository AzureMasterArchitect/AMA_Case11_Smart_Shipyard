"""Fixtures for the Orchestrator integration tests (VAL-I01, VAL-I02).

Every test runs the real Agent Framework workflow in offline LLM mode with local data and the in-process
adapters (Specification/03-architecture.md section 8): no network, no Azure, deterministic results.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from shipyard_common.config import Settings, get_settings
from shipyard_orchestrator.runner import RunDriver

from tests.orchestrator.support import DATA_DIR, REMOTE_VARIABLES, Harness


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    """Offline LLM mode, local JSON state in a tmp folder, dev auth and in-process adapters."""
    monkeypatch.setenv("DATA_BACKEND", "local")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("LLM_MODE", "offline")
    monkeypatch.setenv("LOCAL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SHIPYARD_DATA_DIR", str(DATA_DIR))
    for name in REMOTE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
async def driver(settings: Settings) -> AsyncIterator[RunDriver]:
    run_driver = RunDriver(settings)
    try:
        yield run_driver
    finally:
        await run_driver.close()


@pytest.fixture
def harness(driver: RunDriver) -> Harness:
    return Harness(driver)
