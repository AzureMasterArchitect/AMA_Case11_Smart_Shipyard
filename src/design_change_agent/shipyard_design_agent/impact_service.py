"""Impact derivation inside the enclave (07 §3 steps 3-6, FR-02, SEC-05).

``derive_impact`` is the single code path for the A2A executor and for the Orchestrator's in-process mode.
Only the returned ``ImpactDelta`` (activity IDs, duration deltas, dock needs) may leave the enclave; the change
order text, the extract quantities and the change summary stay inside it. Logs and exceptions carry IDs only.
"""

from __future__ import annotations

import logging
from typing import Any

from opentelemetry import trace
from pydantic import ValidationError
from shipyard_common import impact
from shipyard_common.config import Settings, get_settings
from shipyard_common.contracts import ImpactDelta, ImpactRequest

from . import summary
from .enclave_store import (
    CHANGE_ORDERS,
    DESIGN_EXTRACTS,
    REFERENCE,
    WORK_TYPE_MAP,
    EnclaveStore,
    enclave_store,
    is_safe_name,
)

log = logging.getLogger("shipyard.design_agent")
tracer = trace.get_tracer("shipyard.design_agent")


class ImpactError(Exception):
    """The request cannot be answered (A2A JSON-RPC ``-32602``): unknown change order or hull mismatch."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class EnclaveDataError(ImpactError):
    """The enclave data of a known change order is unusable (A2A JSON-RPC ``-32603``, an internal error)."""


async def _read(store: EnclaveStore, container: str, blob: str) -> Any | None:
    try:
        return await store.read_json(container, blob)
    except ValueError:
        raise EnclaveDataError(f"Enclave blob {container}/{blob} is not valid JSON") from None


async def _load_change_order(store: EnclaveStore, request: ImpactRequest) -> dict[str, Any]:
    change_order = await _read(store, CHANGE_ORDERS, f"{request.change_order_id}.json")
    if change_order is None:
        raise ImpactError("unknown change order")
    if not isinstance(change_order, dict) or change_order.get("changeOrderId") != request.change_order_id:
        raise EnclaveDataError(f"Change order {request.change_order_id} is malformed")
    if change_order.get("hullId") != request.hull_id:
        raise ImpactError(f"hullId {request.hull_id} does not match change order {request.change_order_id}")
    return change_order


async def load_change_order(request: ImpactRequest, settings: Settings | None = None) -> dict[str, Any]:
    """The request's change order; ``ImpactError`` if it is unknown or belongs to another hull."""
    return await _load_change_order(enclave_store(settings or get_settings()), request)


async def _load_extracts(store: EnclaveStore, change_order: dict[str, Any]) -> list[dict[str, Any]]:
    change_order_id = change_order["changeOrderId"]
    references = change_order.get("designExtracts")
    if not isinstance(references, list) or not references:
        raise EnclaveDataError(f"Change order {change_order_id} lists no design extracts")
    extracts: list[dict[str, Any]] = []
    for reference in references:
        container, _, blob = str(reference).partition("/")
        if container != DESIGN_EXTRACTS or not is_safe_name(blob):
            raise EnclaveDataError(f"Change order {change_order_id} has an unsupported extract reference")
        extract = await _read(store, container, blob)
        if not isinstance(extract, dict):
            raise EnclaveDataError(f"A design extract of change order {change_order_id} is missing or malformed")
        extracts.append(extract)
    return extracts


async def derive_impact(
    request: ImpactRequest, settings: Settings | None = None, *, summarize: bool = True
) -> ImpactDelta:
    """Derives the ``ImpactDelta`` of a change order for a hull (deterministic, ``impact.derive_delta``).

    Raises ``ImpactError`` for an unknown change order or a hull mismatch (A2A ``-32602``) and
    ``EnclaveDataError`` (a subclass) for unusable enclave data. With ``summarize`` the enclave change summary
    is started in the background (``summary.drain_summaries`` waits for it); it is never returned.
    """
    settings = settings or get_settings()
    attributes = {"shipyard.change_order_id": request.change_order_id, "shipyard.hull_id": request.hull_id}
    with tracer.start_as_current_span("impact.derive", attributes=attributes) as span:
        store = enclave_store(settings)
        change_order = await _load_change_order(store, request)
        extracts = await _load_extracts(store, change_order)
        work_type_map = await _read(store, REFERENCE, WORK_TYPE_MAP)
        if not isinstance(work_type_map, dict):
            raise EnclaveDataError(f"{REFERENCE}/{WORK_TYPE_MAP} is missing or malformed")
        try:
            delta = impact.derive_delta(change_order, extracts, work_type_map)
            # Only the validated contract model leaves this function (SEC-05).
            delta = ImpactDelta.model_validate(delta.dump())
        except (KeyError, TypeError, ValueError, ValidationError):
            raise EnclaveDataError(f"Impact derivation failed for change order {request.change_order_id}") from None
        activity_ids = [item.activity_id for item in delta.items]
        span.set_attribute("shipyard.activity_ids", activity_ids)
    log.info(
        "Impact delta for %s / %s: activities %s", request.change_order_id, request.hull_id, ", ".join(activity_ids)
    )
    if summarize:
        summary.schedule_summary(store, settings, summary.summary_facts(change_order, extracts, delta))
    return delta
