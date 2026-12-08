"""Fixtures for the yard tools tests: a tmp local store initialised from data/seed and CO-117 offer inputs."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from shipyard_common import impact, partners, planning, screening, store
from shipyard_common.store import LocalJsonStore, Store

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
SEED_DIR = DATA_DIR / "seed"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def _co117_offer_arguments() -> dict[str, dict[str, Any]]:
    """``check_offer`` MCP arguments per subcontractor for the CO-117 window requests (05 section 8).

    Requests come from ``planning.negotiation_request``, replies from the deterministic mock partners
    (``partners.reply``) and screening from the offline heuristic (``screening.heuristic_screen``).
    """
    docs = {name: store.load_seed(SEED_DIR, name) for name in store.PLANNING_CONTAINERS}
    data = planning.PlanningData.from_documents(docs, "H-2601")
    enclave = DATA_DIR / "enclave"
    change_order = _read(enclave / "change-orders" / "CO-117.json")
    extracts = [_read(enclave / ref) for ref in change_order["designExtracts"]]
    delta = impact.derive_delta(change_order, extracts, _read(enclave / "work-type-map.json"))
    projection = planning.project(data, delta)
    arguments: dict[str, dict[str, Any]] = {}
    for wp in planning.affected_work_packages(data, projection):
        request = planning.negotiation_request(data, wp, projection)
        offer = partners.reply(data.subcontractors[wp.subcontractor_id].partner_key, request)
        arguments[wp.subcontractor_id] = {
            "wpId": wp.wp_id,
            "request": request.dump(),
            "offer": offer.dump(),
            "screening": screening.heuristic_screen(offer.note).dump(),
        }
    return arguments


class ReadOnlyStore:
    """Delegates reads to a store, records every call and fails on any write (VAL-U14)."""

    def __init__(self, inner: Store) -> None:
        self._inner = inner
        self.reads: list[tuple[str, str]] = []
        self.writes: list[tuple[str, str]] = []

    def list(self, container: str, where: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        self.reads.append(("list", container))
        return self._inner.list(container, where)

    def get(self, container: str, item_id: str, partition_key: Any) -> dict[str, Any] | None:
        self.reads.append(("get", container))
        return self._inner.get(container, item_id, partition_key)

    def _write(self, method: str, container: str) -> None:
        self.writes.append((method, container))
        raise AssertionError(f"Yard tools must not call Store.{method}({container!r})")

    def upsert(self, container: str, doc: dict[str, Any]) -> dict[str, Any]:
        self._write("upsert", container)
        return doc

    def delete(self, container: str, item_id: str, partition_key: Any) -> None:
        self._write("delete", container)

    def replace_all(self, container: str, docs: Iterable[dict[str, Any]]) -> int:
        self._write("replace_all", container)
        return 0


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture
def seed_store(state_dir: Path) -> LocalJsonStore:
    """Local JSON store in a tmp folder, initialised from data/seed on first read."""
    return LocalJsonStore(state_dir, SEED_DIR)


@pytest.fixture
def read_only_store(seed_store: LocalJsonStore) -> ReadOnlyStore:
    return ReadOnlyStore(seed_store)


@pytest.fixture
def offer_arguments() -> dict[str, dict[str, Any]]:
    """``{"SUB-A" | "SUB-B" | "SUB-C": {"wpId", "request", "offer", "screening"}}`` (a fresh copy per test)."""
    return copy.deepcopy(_co117_offer_arguments())


class FailingStore(ReadOnlyStore):
    """Every read fails, to exercise the unexpected-error path."""

    def list(self, container: str, where: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        raise RuntimeError("store failure with secret connection details")

    def get(self, container: str, item_id: str, partition_key: Any) -> dict[str, Any] | None:
        raise RuntimeError("store failure with secret connection details")


@pytest.fixture
def failing_store(seed_store: LocalJsonStore) -> FailingStore:
    return FailingStore(seed_store)
