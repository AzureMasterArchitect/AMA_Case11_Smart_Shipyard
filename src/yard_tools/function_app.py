"""Azure Functions app of the yard tools MCP server (component C10, Specification/06-interfaces.md section 5).

Python v2 programming model with the Functions MCP extension; the MCP endpoint is ``/runtime/webhooks/mcp``.
Easy Auth authenticates the callers (SEC-08), so host.json sets the MCP webhook authorization level to Anonymous.
The tool logic lives in ``yard_tools.tools`` and is shared with the local MCP server (``yard_tools.local_server``).

Rules of the ``azure-functions`` 1.25.0 MCP decorators followed here:

* no ``from __future__ import annotations`` (property types are inferred from real annotations);
* every tool argument is a keyword parameter with default ``None`` (the wrapper passes only the arguments the client
  sent) and is declared with ``@app.mcp_tool_property`` placed below ``@app.mcp_tool()``;
* the wrapper returns ``str(result)``, so tools return ``json.dumps(...)``.

The extension returns that text as a normal tool result and Python code cannot set ``isError``. Errors are therefore
returned as the text ``{"error": "<code>", "message": "..."}``; clients detect them by the top-level ``error`` key.
"""

import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import azure.functions as func
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from shipyard_common import telemetry
from shipyard_common.store import Store, get_store
from yard_tools.tools import TOOL_SPECS_BY_NAME, ToolError, call_tool

_HERE = Path(__file__).resolve().parent
# The deployed package carries a vendored copy of shipyard_common; use a data folder next to this file if present.
if (_HERE / "data").is_dir():
    os.environ.setdefault("SHIPYARD_DATA_DIR", str(_HERE / "data"))

SERVICE_NAME = "yard-tools"
telemetry.configure(SERVICE_NAME)

log = logging.getLogger("yard_tools")
_tracer = trace.get_tracer("yard_tools")
_store_lock = threading.Lock()
_store: Store | None = None

app = func.FunctionApp()


def get_tool_store() -> Store:
    """Cosmos DB with the app's managed identity in Azure (``AZURE_CLIENT_ID``); local JSON state otherwise."""
    global _store
    with _store_lock:
        if _store is None:
            _store = get_store()
        return _store


def _parent_context(mcp_context: Any) -> otel_context.Context | None:
    """W3C trace context and baggage of the MCP request, when the extension forwards the HTTP headers."""
    try:
        headers = mcp_context["transport"]["properties"]["headers"]
    except (KeyError, TypeError):
        return None
    if not isinstance(headers, dict):
        return None
    carrier = {}
    for key, value in headers.items():
        if isinstance(value, list):
            value = ",".join(str(v) for v in value)
        carrier[str(key).lower()] = str(value)
    if "traceparent" not in carrier:
        return None
    return propagate.extract(carrier)


def run_tool(name: str, arguments: dict[str, Any], mcp_context: Any = None) -> str:
    """Runs a tool and returns its JSON text; failures become ``{"error", "message"}`` JSON."""
    with _tracer.start_as_current_span(f"mcp.tool {name}", context=_parent_context(mcp_context)):
        try:
            result = call_tool(get_tool_store(), name, {k: v for k, v in arguments.items() if v is not None})
        except ToolError as exc:
            result = exc.to_dict()
        except Exception:
            log.exception("Yard tool %s failed", name)
            result = {"error": "INTERNAL", "message": f"Tool {name} failed unexpectedly."}
    return json.dumps(result)


def _described(name: str) -> Callable[[Callable[..., str]], Callable[..., str]]:
    """Sets the tool description (the docstring read by ``@app.mcp_tool()``) from the shared tool specs."""

    def decorator(fn: Callable[..., str]) -> Callable[..., str]:
        fn.__doc__ = TOOL_SPECS_BY_NAME[name].description
        return fn

    return decorator


def _prop(tool: str, argument: str) -> dict[str, Any]:
    """``@app.mcp_tool_property`` arguments from the shared tool specs."""
    prop = TOOL_SPECS_BY_NAME[tool].property(argument)
    property_type = func.McpPropertyType.OBJECT if prop.type == "object" else func.McpPropertyType.STRING
    return {
        "arg_name": prop.name,
        "description": prop.description,
        "property_type": property_type,
        "is_required": prop.required,
    }


@app.mcp_tool()
@app.mcp_tool_property(**_prop("get_hull_schedule", "hullId"))
@_described("get_hull_schedule")
def get_hull_schedule(mcp_context: func.MCPToolContext, hullId: str | None = None) -> str:
    return run_tool("get_hull_schedule", {"hullId": hullId}, mcp_context)


@app.mcp_tool()
@app.mcp_tool_property(**_prop("get_mes_progress", "hullId"))
@_described("get_mes_progress")
def get_mes_progress(mcp_context: func.MCPToolContext, hullId: str | None = None) -> str:
    return run_tool("get_mes_progress", {"hullId": hullId}, mcp_context)


@app.mcp_tool()
@app.mcp_tool_property(**_prop("get_work_packages", "hullId"))
@_described("get_work_packages")
def get_work_packages(mcp_context: func.MCPToolContext, hullId: str | None = None) -> str:
    return run_tool("get_work_packages", {"hullId": hullId}, mcp_context)


@app.mcp_tool()
@app.mcp_tool_property(**_prop("get_permits", "zone"))
@app.mcp_tool_property(**_prop("get_permits", "fromDate"))
@app.mcp_tool_property(**_prop("get_permits", "toDate"))
@_described("get_permits")
def get_permits(
    mcp_context: func.MCPToolContext,
    zone: str | None = None,
    fromDate: str | None = None,
    toDate: str | None = None,
) -> str:
    return run_tool("get_permits", {"zone": zone, "fromDate": fromDate, "toDate": toDate}, mcp_context)


@app.mcp_tool()
@app.mcp_tool_property(**_prop("get_welder_roster", "crew"))
@_described("get_welder_roster")
def get_welder_roster(mcp_context: func.MCPToolContext, crew: str | None = None) -> str:
    return run_tool("get_welder_roster", {"crew": crew}, mcp_context)


@app.mcp_tool()
@app.mcp_tool_property(**_prop("check_offer", "wpId"))
@app.mcp_tool_property(**_prop("check_offer", "request"))
@app.mcp_tool_property(**_prop("check_offer", "offer"))
@app.mcp_tool_property(**_prop("check_offer", "screening"))
@_described("check_offer")
def check_offer(
    mcp_context: func.MCPToolContext,
    wpId: str | None = None,
    request: dict | None = None,
    offer: dict | None = None,
    screening: dict | None = None,
) -> str:
    arguments = {"wpId": wpId, "request": request, "offer": offer, "screening": screening}
    return run_tool("check_offer", arguments, mcp_context)


@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    """Anonymous warm-up and always-ready probe (excluded from Easy Auth)."""
    return func.HttpResponse(json.dumps({"status": "ok"}), mimetype="application/json")
