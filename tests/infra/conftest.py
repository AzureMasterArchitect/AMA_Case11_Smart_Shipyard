"""Fixtures of the infrastructure tests: the azd hook modules and ``scripts/vendor_shared.py``, imported by path."""

from __future__ import annotations

from types import ModuleType

import pytest

from tests.infra.support import REPO_ROOT, load_hook, load_module


@pytest.fixture(scope="session")
def hooklib() -> ModuleType:
    return load_hook("hooklib")


@pytest.fixture(scope="session")
def preprovision() -> ModuleType:
    return load_hook("preprovision")


@pytest.fixture(scope="session")
def postprovision() -> ModuleType:
    return load_hook("postprovision")


@pytest.fixture(scope="session")
def postdeploy() -> ModuleType:
    return load_hook("postdeploy")


@pytest.fixture(scope="session")
def postdown() -> ModuleType:
    return load_hook("postdown")


@pytest.fixture(scope="session")
def vendor_shared() -> ModuleType:
    return load_module("infra_vendor_shared", REPO_ROOT / "scripts" / "vendor_shared.py")
