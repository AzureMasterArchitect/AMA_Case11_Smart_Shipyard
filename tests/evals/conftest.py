"""Fixtures of the evaluation and rehearsal tests (FR-20, FR-21): offline LLM, local data, in-process adapters."""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from shipyard_common.config import get_settings

from evals.scenarios import ScenarioSet, load_scenarios
from evals.targets import InProcessTarget, RunCapture
from tests.orchestrator.support import DATA_DIR, REMOTE_VARIABLES

REPO_ROOT = Path(__file__).resolve().parents[2]


def offline_environment(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setenv("DATA_BACKEND", "local")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("LLM_MODE", "offline")
    monkeypatch.setenv("SHIPYARD_DATA_DIR", str(DATA_DIR))
    monkeypatch.setenv("LOCAL_STATE_DIR", str(root / "state"))
    for name in REMOTE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The environment of ``scripts/run_local.py`` in-process mode; restored after the test."""
    offline_environment(monkeypatch, tmp_path)
    yield tmp_path
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def scenario_set() -> ScenarioSet:
    return load_scenarios()


@pytest.fixture(scope="module")
def captures(tmp_path_factory: pytest.TempPathFactory, scenario_set: ScenarioSet) -> dict[str, RunCapture]:
    """One in-process run per scenario, shared by the checks, mutation and replay tests."""

    async def run_all() -> dict[str, RunCapture]:
        target = InProcessTarget()
        await target.open()
        try:
            return {scenario.id: await target.run(scenario) for scenario in scenario_set.scenarios}
        finally:
            await target.close()

    with pytest.MonkeyPatch.context() as monkeypatch:
        offline_environment(monkeypatch, tmp_path_factory.mktemp("evals"))
        try:
            return asyncio.run(run_all())
        finally:
            get_settings.cache_clear()


@pytest.fixture(scope="session")
def rehearse() -> ModuleType:
    """``scripts/rehearse.py``, imported by path."""
    spec = importlib.util.spec_from_file_location("shipyard_rehearse", REPO_ROOT / "scripts" / "rehearse.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
