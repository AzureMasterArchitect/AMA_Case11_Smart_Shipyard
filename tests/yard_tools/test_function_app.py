"""Yard tools function app: MCP tool triggers registered from the shared tool specs, and their wrappers.

``function_app.py`` is loaded under a unique module name because the Commit API also has a ``function_app.py``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from opentelemetry import trace
from shipyard_common.store import LocalJsonStore, Store
from yard_tools.tools import TOOL_SPECS, call_tool

FUNCTION_APP = Path(__file__).resolve().parents[2] / "src" / "yard_tools" / "function_app.py"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{TRACE_ID}-00f067aa0ba902b7-01"


def load_function_app() -> ModuleType:
    name = "yard_tools_function_app_under_test"
    spec = importlib.util.spec_from_file_location(name, FUNCTION_APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # pragma: no cover - depends on the installed azure-functions version
        sys.modules.pop(name, None)
        pytest.skip(f"function_app.py needs the Functions host: {exc}")
    return module


@pytest.fixture
def function_app(seed_store: LocalJsonStore, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    module = load_function_app()
    monkeypatch.setattr(module, "_store", seed_store)
    yield module
    sys.modules.pop(module.__name__, None)


@pytest.fixture
def registered(function_app: ModuleType) -> dict[str, Any]:
    """The indexed functions by name (``FunctionApp.get_functions()`` may be called only once per app)."""
    return {fn.get_function_name(): fn for fn in function_app.app.get_functions()}


def invoke(registered: dict[str, Any], tool: str, arguments: dict[str, Any], **context: Any) -> dict[str, Any]:
    """Calls the registered wrapper the way the Functions host does: with the MCP context as a JSON string."""
    wrapper = registered[tool].get_user_function()
    text = asyncio.run(wrapper(context=json.dumps({"name": tool, "arguments": arguments, **context})))
    assert isinstance(text, str)
    return json.loads(text)


def test_function_app_registers_the_six_mcp_tools_and_health(registered: dict[str, Any]) -> None:
    """Covers: SEC-08 (VAL-U14)."""
    import azure.functions as func

    assert set(registered) == {spec.name for spec in TOOL_SPECS} | {"health"}
    for spec in TOOL_SPECS:
        trigger = registered[spec.name].get_trigger()
        assert (trigger.tool_name, trigger.description) == (spec.name, spec.description)
        properties = json.loads(trigger.tool_properties)
        assert [
            (p["propertyName"], p["propertyType"], p["isRequired"], p["isArray"], p["description"]) for p in properties
        ] == [(p.name, p.type, p.required, False, p.description) for p in spec.properties]
        binding = json.loads(registered[spec.name].get_function_json())["bindings"][0]
        assert (binding["type"], binding["name"], binding["toolName"]) == ("mcpToolTrigger", "context", spec.name)
    health = registered["health"].get_trigger()
    assert (health.route, [str(getattr(m, "value", m)) for m in health.methods]) == ("health", ["GET"])
    assert health.auth_level == func.AuthLevel.ANONYMOUS


def test_wrappers_return_the_tool_results_as_json(
    registered: dict[str, Any], seed_store: LocalJsonStore, offer_arguments: dict[str, dict[str, Any]]
) -> None:
    """Covers: FR-03, FR-05, FR-07 (VAL-U02, VAL-U05, VAL-U06)."""
    sub_b = offer_arguments["SUB-B"]
    calls: list[tuple[str, dict[str, Any]]] = [
        ("get_hull_schedule", {"hullId": "H-2601"}),
        ("get_mes_progress", {"hullId": "H-2601"}),
        ("get_work_packages", {"hullId": "H-2601"}),
        ("get_permits", {"zone": "DOCK-1", "fromDate": "2026-12-12", "toDate": "2026-12-31"}),
        ("get_permits", {}),
        ("get_welder_roster", {"crew": "HW-CREW-1"}),
        ("check_offer", sub_b),
    ]
    for name, arguments in calls:
        assert invoke(registered, name, arguments) == call_tool(seed_store, name, arguments)

    encoded = {"wpId": sub_b["wpId"], **{k: json.dumps(sub_b[k]) for k in ("request", "offer", "screening")}}
    assert invoke(registered, "check_offer", encoded) == call_tool(seed_store, "check_offer", sub_b)
    assert invoke(registered, "check_offer", sub_b)["priceDeltaUsd"] == 96_000


def test_wrapper_errors_are_error_json(
    function_app: ModuleType, registered: dict[str, Any], monkeypatch: pytest.MonkeyPatch, failing_store: Store
) -> None:
    """Covers: SEC-08, FR-07 (VAL-U14, VAL-U05)."""
    assert invoke(registered, "get_hull_schedule", {"hullId": "H-9999"}) == {
        "error": "NOT_FOUND",
        "message": "Hull H-9999 was not found.",
    }
    assert invoke(registered, "get_mes_progress", {}) == {
        "error": "INVALID_REQUEST",
        "message": "Argument 'hullId' is required.",
    }
    assert invoke(registered, "get_permits", {"toDate": "soon"})["error"] == "INVALID_REQUEST"

    monkeypatch.setattr(function_app, "_store", failing_store)
    assert invoke(registered, "get_welder_roster", {}) == {
        "error": "INTERNAL",
        "message": "Tool get_welder_roster failed unexpectedly.",
    }


def test_wrappers_do_not_write(
    function_app: ModuleType,
    registered: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    read_only_store: Any,
    offer_arguments: dict[str, Any],
) -> None:
    """Covers: SEC-08 (VAL-U14)."""
    monkeypatch.setattr(function_app, "_store", read_only_store)

    for spec in TOOL_SPECS:
        arguments = offer_arguments["SUB-C"] if spec.name == "check_offer" else {"hullId": "H-2601"}
        names = {p.name for p in spec.properties}
        result = invoke(registered, spec.name, {k: v for k, v in arguments.items() if k in names})
        assert "error" not in result, result

    assert read_only_store.writes == []


def test_mcp_request_trace_context_is_continued(function_app: ModuleType, registered: dict[str, Any]) -> None:
    """Covers: NFR-06 (VAL-C05)."""
    headers = {"Traceparent": [TRACEPARENT], "Content-Type": "application/json"}
    parent = function_app._parent_context({"transport": {"properties": {"headers": headers}}})

    assert parent is not None
    assert trace.get_current_span(parent).get_span_context().trace_id == int(TRACE_ID, 16)
    assert function_app._parent_context({"transport": {"properties": {"headers": {"x": "y"}}}}) is None
    assert function_app._parent_context({"arguments": {}}) is None
    assert function_app._parent_context(None) is None
    traced = invoke(
        registered, "get_mes_progress", {"hullId": "H-2601"}, transport={"properties": {"headers": headers}}
    )
    assert traced["hullId"] == "H-2601"


def test_health_route(registered: dict[str, Any]) -> None:
    """Covers: NFR-07 (VAL-I03)."""
    import azure.functions as func

    handler = registered["health"].get_user_function()
    response = handler(func.HttpRequest("GET", "/api/health", body=b""))

    assert (response.status_code, response.mimetype, json.loads(response.get_body())) == (
        200,
        "application/json",
        {"status": "ok"},
    )


def test_function_app_source_follows_the_decorator_rules() -> None:
    """Covers: SEC-08 (VAL-U14)."""
    source = FUNCTION_APP.read_text(encoding="utf-8")

    assert re.search(r"^from __future__ import", source, re.MULTILINE) is None
    blocks = source.split("\n@app.mcp_tool()\n")[1:]
    assert len(blocks) == len(TOOL_SPECS)
    for block in blocks:
        decorators = block.split("\ndef ", 1)[0]
        assert decorators.startswith("@app.mcp_tool_property(")
