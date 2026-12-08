"""Read-only yard tools (Specification/06-interfaces.md section 5).

Each tool is a plain, side-effect-free function ``(store, arguments) -> result``:

* ``arguments`` is the MCP ``arguments`` object exactly as sent over MCP: camelCase keys; object arguments may be
  JSON objects or JSON-encoded strings.
* The result is the JSON-serialisable dict that the MCP tool returns (serialised with ``json.dumps``).

No tool writes to the store (SEC-08, VAL-U14). ``function_app.py`` (Azure Functions MCP extension) and
``local_server.py`` (local multi-process mode) expose exactly the tools described by ``TOOL_SPECS``; the
Orchestrator calls ``call_tool`` / ``TOOLS`` directly in in-process mode.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from shipyard_common import offers
from shipyard_common.contracts import (
    HULL_ID_PATTERN,
    Activity,
    Contract,
    Dock,
    Hull,
    MesProgress,
    PartnerOffer,
    Permit,
    ScreeningResult,
    Subcontractor,
    Welder,
    WorkPackage,
    WorkPackageRequest,
)
from shipyard_common.store import Store

ErrorCode = Literal["NOT_FOUND", "INVALID_REQUEST"]
ToolFunction = Callable[[Store, dict[str, Any]], dict[str, Any]]

_HULL_ID = re.compile(HULL_ID_PATTERN)
_ENTITY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ToolError(Exception):
    """A tool failure, returned to the caller as ``{"error": code, "message": message}``.

    ``code`` is ``NOT_FOUND`` (unknown hull or work package) or ``INVALID_REQUEST`` (invalid arguments or an
    unknown tool).
    """

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"error": self.code, "message": self.message}


# ---------------------------------------------------------------------------
# Tool descriptions shared by function_app.py and local_server.py
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ToolProperty:
    name: str
    type: Literal["string", "object"]
    description: str
    required: bool = False


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    properties: tuple[ToolProperty, ...] = ()

    def property(self, name: str) -> ToolProperty:
        return next(p for p in self.properties if p.name == name)

    def input_schema(self) -> dict[str, Any]:
        """JSON schema of the MCP ``arguments`` object."""
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {p.name: {"type": p.type, "description": p.description} for p in self.properties},
        }
        required = [p.name for p in self.properties if p.required]
        if required:
            schema["required"] = required
        return schema


_HULL_ID_PROPERTY = ToolProperty("hullId", "string", "Hull ID, for example H-2601.", required=True)

TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "get_hull_schedule",
        "Current schedule of a hull: the hull record, its activities (day indexes relative to the hull's "
        "planStartDate; finish days are exclusive), all docks with their bookings, and the current schedule version.",
        (_HULL_ID_PROPERTY,),
    ),
    ToolSpec(
        "get_mes_progress",
        "Progress reported by the simulated MES (percent complete per activity) for a hull.",
        (_HULL_ID_PROPERTY,),
    ),
    ToolSpec(
        "get_work_packages",
        "Subcontracted work packages of a hull, with the contracts (envelope and clauses) and the subcontractors "
        "they reference.",
        (_HULL_ID_PROPERTY,),
    ),
    ToolSpec(
        "get_permits",
        "Permits to work whose validity overlaps the range [fromDate, toDate]. The zone matches exactly or as a "
        "zone prefix (DOCK-1 matches DOCK-1/ER). All arguments are optional.",
        (
            ToolProperty("zone", "string", "Zone or zone prefix, for example DOCK-1/ER or DOCK-1."),
            ToolProperty("fromDate", "string", "Start of the date range, YYYY-MM-DD (inclusive)."),
            ToolProperty("toDate", "string", "End of the date range, YYYY-MM-DD (inclusive)."),
        ),
    ),
    ToolSpec(
        "get_welder_roster",
        "Pseudonymised welder roster: welder IDs, crews, certifications, hot-work certification and "
        "unavailability. Contains no names or personal data.",
        (ToolProperty("crew", "string", "Optional crew filter, for example HW-CREW-1."),),
    ),
    ToolSpec(
        "check_offer",
        "Checks a partner offer against the contract envelope of the work package (price cap, window shift and "
        "finish, duration fit, notice period, prompt-injection screening). Returns an OfferCheck with the "
        "violations, their contract clause IDs and the price delta in USD.",
        (
            ToolProperty("wpId", "string", "Work package ID, for example WP-H2601-WELD-ER.", required=True),
            ToolProperty(
                "request",
                "object",
                "The WorkPackageRequest sent to the partner (JSON object or JSON-encoded string).",
                required=True,
            ),
            ToolProperty(
                "offer",
                "object",
                "The PartnerOffer received from the partner (JSON object or JSON-encoded string).",
                required=True,
            ),
            ToolProperty(
                "screening",
                "object",
                "Optional ScreeningResult of the partner's note (JSON object or JSON-encoded string).",
            ),
        ),
    ),
)

TOOL_SPECS_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
def _string_arg(arguments: dict[str, Any], name: str, *, required: bool = False) -> str | None:
    value = arguments.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ToolError("INVALID_REQUEST", f"Argument '{name}' is required.")
        return None
    if not isinstance(value, str):
        raise ToolError("INVALID_REQUEST", f"Argument '{name}' must be a string.")
    return value.strip()


def _hull_id_arg(arguments: dict[str, Any]) -> str:
    hull_id = _string_arg(arguments, "hullId", required=True)
    assert hull_id is not None
    if not _HULL_ID.fullmatch(hull_id):
        raise ToolError("INVALID_REQUEST", "Argument 'hullId' must look like H-2601.")
    return hull_id


def _entity_id_arg(arguments: dict[str, Any], name: str) -> str:
    value = _string_arg(arguments, name, required=True)
    assert value is not None
    if not _ENTITY_ID.fullmatch(value):
        raise ToolError("INVALID_REQUEST", f"Argument '{name}' is not a valid ID.")
    return value


def _date_arg(arguments: dict[str, Any], name: str) -> date | None:
    value = _string_arg(arguments, name)
    if value is None:
        return None
    try:
        if not _ISO_DATE.fullmatch(value):
            raise ValueError(value)
        return date.fromisoformat(value)
    except ValueError:
        raise ToolError("INVALID_REQUEST", f"Argument '{name}' must be a date in the form YYYY-MM-DD.") from None


def _validation_summary(exc: ValidationError) -> str:
    # Field locations and messages only: the rejected values are partner data.
    return "; ".join(f"{'.'.join(str(p) for p in err['loc']) or 'value'}: {err['msg']}" for err in exc.errors())


def _object_arg[ModelT: BaseModel](
    arguments: dict[str, Any], name: str, model: type[ModelT], *, required: bool = True
) -> ModelT | None:
    value = arguments.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ToolError("INVALID_REQUEST", f"Argument '{name}' is required.")
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ToolError("INVALID_REQUEST", f"Argument '{name}' must be a JSON object.") from None
    if not isinstance(value, dict):
        raise ToolError("INVALID_REQUEST", f"Argument '{name}' must be a JSON object.")
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        raise ToolError(
            "INVALID_REQUEST", f"Argument '{name}' is not a valid {model.__name__}: {_validation_summary(exc)}"
        ) from None


# ---------------------------------------------------------------------------
# Store lookups (reads only)
# ---------------------------------------------------------------------------
def _hull(store: Store, hull_id: str) -> Hull:
    doc = store.get("hulls", hull_id, hull_id)  # hull documents use the hull ID as id and partition key
    if doc is None:
        raise ToolError("NOT_FOUND", f"Hull {hull_id} was not found.")
    return Hull.model_validate(doc)


def _zone_matches(permit_zone: str, zone: str) -> bool:
    permit_zone, zone = permit_zone.upper(), zone.upper().rstrip("/")
    return permit_zone == zone or permit_zone.startswith(zone + "/")


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def get_hull_schedule(store: Store, arguments: dict[str, Any]) -> dict[str, Any]:
    """``{"hull", "activities", "docks", "scheduleVersion"}`` for one hull."""
    hull = _hull(store, _hull_id_arg(arguments))
    activities = sorted(
        (Activity.model_validate(a) for a in store.list("activities", {"hullId": hull.hull_id})),
        key=lambda a: a.activity_id,
    )
    docks = sorted((Dock.model_validate(d) for d in store.list("docks")), key=lambda d: d.dock_id)
    return {
        "hull": hull.dump(),
        "activities": [a.dump() for a in activities],
        "docks": [d.dump() for d in docks],
        "scheduleVersion": hull.current_schedule_version,
    }


def get_mes_progress(store: Store, arguments: dict[str, Any]) -> dict[str, Any]:
    """``{"hullId", "progress"}``: simulated MES progress of one hull."""
    hull = _hull(store, _hull_id_arg(arguments))
    progress = sorted(
        (MesProgress.model_validate(m) for m in store.list("mesProgress", {"hullId": hull.hull_id})),
        key=lambda m: m.activity_id,
    )
    return {"hullId": hull.hull_id, "progress": [m.dump() for m in progress]}


def get_work_packages(store: Store, arguments: dict[str, Any]) -> dict[str, Any]:
    """``{"workPackages", "contracts", "subcontractors"}``; only contracts and subcontractors that are referenced."""
    hull = _hull(store, _hull_id_arg(arguments))
    packages = sorted(
        (WorkPackage.model_validate(w) for w in store.list("workPackages", {"hullId": hull.hull_id})),
        key=lambda w: w.wp_id,
    )
    contract_ids = {w.contract_id for w in packages}
    subcontractor_ids = {w.subcontractor_id for w in packages}
    contracts = sorted(
        (Contract.model_validate(c) for c in store.list("contracts") if c.get("contractId") in contract_ids),
        key=lambda c: c.contract_id,
    )
    subcontractors = sorted(
        (
            Subcontractor.model_validate(s)
            for s in store.list("subcontractors")
            if s.get("subcontractorId") in subcontractor_ids
        ),
        key=lambda s: s.subcontractor_id,
    )
    return {
        "workPackages": [w.dump() for w in packages],
        "contracts": [c.dump() for c in contracts],
        "subcontractors": [s.dump() for s in subcontractors],
    }


def get_permits(store: Store, arguments: dict[str, Any]) -> dict[str, Any]:
    """``{"permits"}``: permits of the zone (exact or prefix) whose validity overlaps ``[fromDate, toDate]``."""
    zone = _string_arg(arguments, "zone")
    from_date = _date_arg(arguments, "fromDate")
    to_date = _date_arg(arguments, "toDate")
    if from_date and to_date and to_date < from_date:
        raise ToolError("INVALID_REQUEST", "Argument 'toDate' must not be before 'fromDate'.")
    permits = []
    for doc in store.list("permits"):
        permit = Permit.model_validate(doc)
        if zone and not _zone_matches(permit.zone, zone):
            continue
        if to_date and permit.valid_from > to_date:
            continue
        if from_date and permit.valid_to < from_date:
            continue
        permits.append(permit)
    permits.sort(key=lambda p: p.permit_id)
    return {"permits": [p.dump() for p in permits]}


def get_welder_roster(store: Store, arguments: dict[str, Any]) -> dict[str, Any]:
    """``{"welders"}``: pseudonymised roster, optionally of one crew (DATA-04)."""
    crew = _string_arg(arguments, "crew")
    welders = sorted(
        (Welder.model_validate(w) for w in store.list("welders", {"crew": crew} if crew else None)),
        key=lambda w: w.welder_id,
    )
    return {"welders": [w.dump() for w in welders]}


def check_offer(store: Store, arguments: dict[str, Any]) -> dict[str, Any]:
    """``OfferCheck`` of a partner offer against the work package's contract envelope (``offers.check_offer``)."""
    wp_id = _entity_id_arg(arguments, "wpId")
    request = _object_arg(arguments, "request", WorkPackageRequest)
    offer = _object_arg(arguments, "offer", PartnerOffer)
    screening = _object_arg(arguments, "screening", ScreeningResult, required=False)
    assert request is not None and offer is not None
    wp_docs = store.list("workPackages", {"wpId": wp_id})
    if not wp_docs:
        raise ToolError("NOT_FOUND", f"Work package {wp_id} was not found.")
    wp = WorkPackage.model_validate(wp_docs[0])
    contract_doc = store.get("contracts", wp.contract_id, wp.contract_id)
    if contract_doc is None:
        raise ToolError("NOT_FOUND", f"Contract {wp.contract_id} of work package {wp_id} was not found.")
    hull = _hull(store, wp.hull_id)
    result = offers.check_offer(Contract.model_validate(contract_doc), wp, request, offer, hull.status_date, screening)
    return result.dump()


TOOLS: dict[str, ToolFunction] = {
    "get_hull_schedule": get_hull_schedule,
    "get_mes_progress": get_mes_progress,
    "get_work_packages": get_work_packages,
    "get_permits": get_permits,
    "get_welder_roster": get_welder_roster,
    "check_offer": check_offer,
}


def call_tool(store: Store, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Runs one tool by its MCP name. Raises ``ToolError`` (``INVALID_REQUEST`` for an unknown tool)."""
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError("INVALID_REQUEST", f"Unknown tool '{name}'.")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ToolError("INVALID_REQUEST", "Tool arguments must be a JSON object.")
    return tool(store, arguments)
