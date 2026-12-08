"""Enclave data access (07 §3, 05 §5): Blob Storage in Azure, the ``data/enclave`` folder locally.

Containers: ``change-orders``, ``design-extracts`` and ``reference`` are read with the agent's managed identity
(Storage Blob Data Reader); ``impact-summaries`` is the only container it writes to (08 §4, R15/R16).
Locally ``reference`` blobs sit at the root of ``data/enclave`` and summaries go to
``<LOCAL_STATE_DIR>/enclave/impact-summaries``.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Protocol

from shipyard_common.config import Settings, credential

CHANGE_ORDERS = "change-orders"
DESIGN_EXTRACTS = "design-extracts"
REFERENCE = "reference"
IMPACT_SUMMARIES = "impact-summaries"
WORK_TYPE_MAP = "work-type-map.json"
SUMMARY_CONTENT_TYPE = "text/markdown; charset=utf-8"

_LOCAL_DIRS = {CHANGE_ORDERS: CHANGE_ORDERS, DESIGN_EXTRACTS: DESIGN_EXTRACTS, REFERENCE: "."}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class EnclaveStore(Protocol):
    async def read_json(self, container: str, blob: str) -> Any | None:
        """The parsed JSON blob, ``None`` if it does not exist; ``ValueError`` if it is not valid JSON."""
        ...

    async def write_summary(self, change_order_id: str, name: str, text: str) -> str:
        """Writes ``impact-summaries/<changeOrderId>/<name>.md`` and returns that location."""
        ...


def is_safe_name(name: str) -> bool:
    """A single path segment of letters, digits, ``.``, ``_`` and ``-`` (no traversal, no nesting)."""
    return bool(_NAME.fullmatch(name)) and ".." not in name


def _check(container: str, blob: str) -> None:
    if container not in _LOCAL_DIRS or not is_safe_name(blob):
        raise ValueError("Unsupported enclave blob reference")


def summary_location(change_order_id: str, name: str) -> str:
    if not (is_safe_name(change_order_id) and is_safe_name(name)):
        raise ValueError("Unsupported summary name")
    return f"{IMPACT_SUMMARIES}/{change_order_id}/{name}.md"


class LocalEnclaveStore:
    def __init__(self, enclave_dir: Path, state_dir: Path) -> None:
        self.root = enclave_dir.resolve()
        self.summaries_dir = state_dir / "enclave" / IMPACT_SUMMARIES

    def _path(self, container: str, blob: str) -> Path:
        _check(container, blob)
        path = (self.root / _LOCAL_DIRS[container] / blob).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Unsupported enclave blob reference")
        return path

    async def read_json(self, container: str, blob: str) -> Any | None:
        path = self._path(container, blob)
        try:
            text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        except FileNotFoundError:
            return None
        return json.loads(text)

    async def write_summary(self, change_order_id: str, name: str, text: str) -> str:
        location = summary_location(change_order_id, name)
        path = self.summaries_dir / change_order_id / f"{name}.md"
        await asyncio.to_thread(_write_text, path, text)
        return location


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class AzureEnclaveStore:
    """Enclave Blob Storage through the async SDK with the agent's managed identity (no shared keys)."""

    def __init__(self, endpoint: str, token_credential: Any) -> None:
        from azure.storage.blob.aio import BlobServiceClient

        self._client = BlobServiceClient(endpoint, credential=token_credential)

    async def read_json(self, container: str, blob: str) -> Any | None:
        from azure.core.exceptions import ResourceNotFoundError

        _check(container, blob)
        try:
            downloader = await self._client.get_blob_client(container, blob).download_blob()
            raw = await downloader.readall()
        except ResourceNotFoundError:
            return None
        return json.loads(raw)

    async def write_summary(self, change_order_id: str, name: str, text: str) -> str:
        from azure.storage.blob import ContentSettings

        location = summary_location(change_order_id, name)
        await self._client.get_blob_client(IMPACT_SUMMARIES, f"{change_order_id}/{name}.md").upload_blob(
            text.encode("utf-8"), overwrite=True, content_settings=ContentSettings(content_type=SUMMARY_CONTENT_TYPE)
        )
        return location

    async def close(self) -> None:
        await self._client.close()


_azure_stores: dict[str, AzureEnclaveStore] = {}
_credential: Any = None


def agent_credential() -> Any:
    """The async credential of the agent identity (``id-design-agent`` via ``AZURE_CLIENT_ID``), shared."""
    global _credential
    if _credential is None:
        _credential = credential(aio=True)
    return _credential


def enclave_store(settings: Settings) -> EnclaveStore:
    if settings.local_data:
        return LocalEnclaveStore(settings.enclave_dir, settings.local_state_dir)
    endpoint = settings.enclave_blob_endpoint
    if not endpoint:
        raise RuntimeError("ENCLAVE_BLOB_ENDPOINT is required with DATA_BACKEND=azure")
    if endpoint not in _azure_stores:
        _azure_stores[endpoint] = AzureEnclaveStore(endpoint, agent_credential())
    return _azure_stores[endpoint]


async def aclose() -> None:
    """Closes the Blob Storage clients and the credential (application shutdown)."""
    global _credential
    stores = list(_azure_stores.values())
    _azure_stores.clear()
    for store in stores:
        await store.close()
    if _credential is not None:
        token_credential, _credential = _credential, None
        await token_credential.close()
