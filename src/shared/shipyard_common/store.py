"""Document store abstraction: Cosmos DB in Azure, JSON files locally (DATA_BACKEND).

Container names and partition keys are defined once here and mirrored in
``infra/modules/tower/cosmos.bicep`` (Specification/05-data-model-and-mock-data.md).
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol

from .config import Settings, credential, get_settings

_FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

CONTAINERS: dict[str, str] = {
    "hulls": "/hullId",
    "docks": "/dockId",
    "blocks": "/hullId",
    "activities": "/hullId",
    "workPackages": "/hullId",
    "contracts": "/contractId",
    "subcontractors": "/subcontractorId",
    "permits": "/zone",
    "welders": "/crew",
    "mesProgress": "/hullId",
    "scheduleVersions": "/hullId",
    "proposals": "/runId",
    "runs": "/runId",
    "checkpoints": "/workflow_name",
}

# Re-seeded from data/seed by the reset operation (FR-16, DATA-02). Proposals, runs and checkpoints are kept.
OPERATIONAL_CONTAINERS: tuple[str, ...] = (
    "hulls",
    "docks",
    "blocks",
    "activities",
    "workPackages",
    "contracts",
    "subcontractors",
    "permits",
    "welders",
    "mesProgress",
    "scheduleVersions",
)

PLANNING_CONTAINERS: tuple[str, ...] = (
    "hulls",
    "activities",
    "docks",
    "contracts",
    "workPackages",
    "permits",
    "welders",
    "subcontractors",
)


def partition_value(container: str, doc: dict[str, Any]) -> Any:
    field = CONTAINERS[container].lstrip("/")
    if field not in doc:
        raise ValueError(f"Document {doc.get('id')!r} for container {container!r} has no partition key {field!r}")
    return doc[field]


def _matches(doc: dict[str, Any], where: dict[str, Any] | None) -> bool:
    return all(doc.get(k) == v for k, v in (where or {}).items())


class Store(Protocol):
    def list(self, container: str, where: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...

    def get(self, container: str, item_id: str, partition_key: Any) -> dict[str, Any] | None: ...

    def upsert(self, container: str, doc: dict[str, Any]) -> dict[str, Any]: ...

    def delete(self, container: str, item_id: str, partition_key: Any) -> None: ...

    def replace_all(self, container: str, docs: Iterable[dict[str, Any]]) -> int: ...


class LocalJsonStore:
    """One JSON array file per container under ``state_dir``. Initialised from ``seed_dir`` on first use.

    Files are re-read on every call and written atomically, so several local processes can share them.
    """

    def __init__(self, state_dir: Path, seed_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.seed_dir = Path(seed_dir)
        self._lock = threading.RLock()
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, container: str) -> Path:
        if container not in CONTAINERS:
            raise KeyError(f"Unknown container {container!r}")
        return self.state_dir / f"{container}.json"

    def _read(self, container: str) -> list[dict[str, Any]]:
        path = self._path(container)
        if not path.exists():
            seed = self.seed_dir / f"{container}.json"
            docs = json.loads(seed.read_text(encoding="utf-8")) if seed.exists() else []
            self._write(container, docs)
            return docs
        return json.loads(path.read_text(encoding="utf-8"))

    def _write(self, container: str, docs: list[dict[str, Any]]) -> None:
        path = self._path(container)
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(docs, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, path)

    def list(self, container: str, where: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return [d for d in self._read(container) if _matches(d, where)]

    def get(self, container: str, item_id: str, partition_key: Any) -> dict[str, Any] | None:
        with self._lock:
            return next(
                (
                    d
                    for d in self._read(container)
                    if d.get("id") == item_id and partition_value(container, d) == partition_key
                ),
                None,
            )

    def upsert(self, container: str, doc: dict[str, Any]) -> dict[str, Any]:
        pk = partition_value(container, doc)
        with self._lock:
            docs = [
                d
                for d in self._read(container)
                if not (d.get("id") == doc["id"] and partition_value(container, d) == pk)
            ]
            docs.append(doc)
            self._write(container, docs)
        return doc

    def delete(self, container: str, item_id: str, partition_key: Any) -> None:
        with self._lock:
            docs = self._read(container)
            self._write(
                container,
                [d for d in docs if not (d.get("id") == item_id and partition_value(container, d) == partition_key)],
            )

    def replace_all(self, container: str, docs: Iterable[dict[str, Any]]) -> int:
        items = list(docs)
        for doc in items:
            partition_value(container, doc)
        with self._lock:
            self._write(container, items)
        return len(items)

    def reset(self) -> None:
        """Deletes the local state so the next read starts from the seed (tests and run_local)."""
        with self._lock:
            for path in self.state_dir.glob("*.json"):
                path.unlink()


class CosmosStore:
    """Cosmos DB NoSQL with Microsoft Entra authentication (local auth is disabled, SEC-01)."""

    def __init__(self, endpoint: str, database: str, agent: str | None = None, token_credential: Any = None) -> None:
        self._endpoint = endpoint
        self._database = database
        self._agent = agent
        self._token_credential = token_credential
        self._db: Any = None
        self._lock = threading.Lock()

    def _database_client(self) -> Any:
        # CosmosClient contacts the account when it is created. Creating it on first use lets services start (and
        # answer /healthz) while data-plane role assignments are still propagating after `azd provision`.
        if self._db is None:
            with self._lock:
                if self._db is None:
                    from azure.cosmos import CosmosClient

                    client = CosmosClient(self._endpoint, credential=self._token_credential or credential(self._agent))
                    self._db = client.get_database_client(self._database)
        return self._db

    def _container(self, container: str) -> Any:
        if container not in CONTAINERS:
            raise KeyError(f"Unknown container {container!r}")
        return self._database_client().get_container_client(container)

    def list(self, container: str, where: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        clauses, params = [], []
        for i, (key, value) in enumerate(sorted((where or {}).items())):
            if not _FIELD_NAME.fullmatch(key):
                raise ValueError(f"Invalid field name {key!r}")
            clauses.append(f"c.{key} = @p{i}")
            params.append({"name": f"@p{i}", "value": value})
        # Field names are validated above and values are parameterised.
        query = "SELECT * FROM c" + (" WHERE " + " AND ".join(clauses) if clauses else "")  # noqa: S608
        items = self._container(container).query_items(query, parameters=params, enable_cross_partition_query=True)
        return [_strip_system(i) for i in items]

    def get(self, container: str, item_id: str, partition_key: Any) -> dict[str, Any] | None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            return _strip_system(self._container(container).read_item(item_id, partition_key=partition_key))
        except CosmosResourceNotFoundError:
            return None

    def upsert(self, container: str, doc: dict[str, Any]) -> dict[str, Any]:
        partition_value(container, doc)
        return _strip_system(self._container(container).upsert_item(doc))

    def delete(self, container: str, item_id: str, partition_key: Any) -> None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            self._container(container).delete_item(item_id, partition_key=partition_key)
        except CosmosResourceNotFoundError:
            pass

    def replace_all(self, container: str, docs: Iterable[dict[str, Any]]) -> int:
        items = list(docs)
        keep = {(d["id"], json.dumps(partition_value(container, d))) for d in items}
        for existing in self.list(container):
            key = (existing["id"], json.dumps(partition_value(container, existing)))
            if key not in keep:
                self.delete(container, existing["id"], partition_value(container, existing))
        for doc in items:
            self.upsert(container, doc)
        return len(items)


def _strip_system(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def get_store(agent: str | None = None, settings: Settings | None = None) -> Store:
    settings = settings or get_settings()
    if settings.local_data:
        return LocalJsonStore(settings.local_state_dir, settings.seed_dir)
    return CosmosStore(settings.cosmos_endpoint, settings.cosmos_database, agent)


def load_seed(seed_dir: Path, container: str) -> list[dict[str, Any]]:
    path = Path(seed_dir) / f"{container}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def load_planning_documents(store: Store, hull_id: str = "H-2601") -> dict[str, list[dict[str, Any]]]:
    """Documents needed by ``planning.PlanningData.from_documents``."""
    return {name: store.list(name) for name in PLANNING_CONTAINERS}


def reseed(store: Store, seed_dir: Path) -> dict[str, int]:
    """Restores the operational containers to the baseline (FR-16, DATA-02)."""
    return {name: store.replace_all(name, load_seed(seed_dir, name)) for name in OPERATIONAL_CONTAINERS}
