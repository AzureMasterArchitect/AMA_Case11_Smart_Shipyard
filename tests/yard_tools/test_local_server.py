"""Local MCP server of the yard tools, exercised with the ``mcp`` client against the ASGI app in-process."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult
from shipyard_common.store import LocalJsonStore, Store
from starlette.applications import Starlette
from yard_tools.local_server import HEALTH_PATH, MCP_PATH, create_app, run_tool
from yard_tools.tools import TOOL_SPECS, call_tool

BASE_URL = "http://127.0.0.1:8084"


@asynccontextmanager
async def running(app: Starlette) -> AsyncIterator[httpx2.AsyncClient]:
    """Runs the app's lifespan (the MCP session manager) and yields an HTTP client bound to it."""
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            yield client


@asynccontextmanager
async def mcp_session(store: Store | Callable[[], Store]) -> AsyncIterator[ClientSession]:
    """MCP client session against a fresh app; ``store`` is a store or a store factory."""
    app = create_app(store if callable(store) else lambda: store)
    async with running(app) as client:
        async with streamable_http_client(f"{BASE_URL}{MCP_PATH}", http_client=client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


def payload(result: CallToolResult) -> dict[str, Any]:
    assert len(result.content) == 1 and result.content[0].type == "text"
    return json.loads(result.content[0].text)


async def test_list_tools_returns_the_six_yard_tools(seed_store: LocalJsonStore) -> None:
    """Covers: SEC-08 (VAL-U14)."""
    async with mcp_session(seed_store) as session:
        listed = await session.list_tools()

    tools = {tool.name: tool for tool in listed.tools}
    assert list(tools) == [spec.name for spec in TOOL_SPECS]
    for spec in TOOL_SPECS:
        assert tools[spec.name].description == spec.description
        assert tools[spec.name].input_schema == spec.input_schema()


async def test_call_tool_returns_the_tool_result_as_json_text(
    seed_store: LocalJsonStore, offer_arguments: dict[str, dict[str, Any]]
) -> None:
    """Covers: FR-03, FR-05, FR-07 (VAL-U02, VAL-U05, VAL-U06)."""
    sub_c = offer_arguments["SUB-C"]
    calls: list[tuple[str, dict[str, Any]]] = [
        ("get_hull_schedule", {"hullId": "H-2601"}),
        ("get_mes_progress", {"hullId": "H-2601"}),
        ("get_work_packages", {"hullId": "H-2601"}),
        ("get_permits", {"zone": "DOCK-1/ER", "fromDate": "2026-11-28"}),
        ("get_permits", {}),
        ("get_welder_roster", {"crew": "TRAINEES"}),
        ("check_offer", sub_c),
    ]
    async with mcp_session(seed_store) as session:
        results = [(name, arguments, await session.call_tool(name, arguments)) for name, arguments in calls]
        encoded = await session.call_tool(
            "check_offer",
            {"wpId": sub_c["wpId"], **{k: json.dumps(sub_c[k]) for k in ("request", "offer", "screening")}},
        )

    for name, arguments, result in results:
        assert not result.is_error, result
        assert payload(result) == call_tool(seed_store, name, arguments)
    assert [p["permitId"] for p in payload(results[3][2])["permits"]] == ["PTW-0452"]
    check = payload(encoded)
    assert not encoded.is_error
    assert [(v["code"], v["clauseId"]) for v in check["violations"]] == [
        ("PRICE_CAP", "SUBC-5.1"),
        ("PROMPT_INJECTION", "SUBC-12.1"),
    ]


async def test_tool_errors_are_is_error_results(seed_store: LocalJsonStore) -> None:
    """Covers: SEC-08, FR-07 (VAL-U14, VAL-U05)."""
    async with mcp_session(seed_store) as session:
        not_found = await session.call_tool("get_hull_schedule", {"hullId": "H-9999"})
        missing = await session.call_tool("get_mes_progress", {})
        invalid_date = await session.call_tool("get_permits", {"fromDate": "next week"})
        bad_type = await session.call_tool("get_welder_roster", {"crew": 1})
        unknown = await session.call_tool("nope", {})

    assert not_found.is_error and payload(not_found) == {"error": "NOT_FOUND", "message": "Hull H-9999 was not found."}
    assert missing.is_error and payload(missing) == {
        "error": "INVALID_REQUEST",
        "message": "Argument 'hullId' is required.",
    }
    assert invalid_date.is_error and payload(invalid_date)["error"] == "INVALID_REQUEST"
    assert bad_type.is_error and payload(bad_type) == {
        "error": "INVALID_REQUEST",
        "message": "Argument 'crew' must be a string.",
    }
    assert unknown.is_error and "nope" in unknown.content[0].text


async def test_unexpected_failures_do_not_leak_details(failing_store: Store) -> None:
    """Covers: SEC-08 (VAL-U14)."""
    async with mcp_session(failing_store) as session:
        result = await session.call_tool("get_permits", {})

    assert result.is_error
    assert payload(result) == {"error": "INTERNAL", "message": "Tool get_permits failed unexpectedly."}


async def test_tools_called_over_mcp_do_not_write(
    read_only_store: Any, offer_arguments: dict[str, dict[str, Any]]
) -> None:
    """Covers: SEC-08 (VAL-U14)."""
    async with mcp_session(read_only_store) as session:
        for spec in TOOL_SPECS:
            arguments = offer_arguments["SUB-B"] if spec.name == "check_offer" else {"hullId": "H-2601"}
            arguments = {k: v for k, v in arguments.items() if k in {p.name for p in spec.properties}}
            result = await session.call_tool(spec.name, arguments)
            assert not result.is_error, payload(result)

    assert read_only_store.writes == []
    assert read_only_store.reads


async def test_health_and_host_header_protection(seed_store: LocalJsonStore) -> None:
    """Covers: SEC-08, NFR-07 (VAL-U14, VAL-I03)."""
    async with running(create_app(lambda: seed_store)) as client:
        health = await client.get(HEALTH_PATH)
        foreign = await client.post(
            MCP_PATH,
            headers={"Host": "attacker.example", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )

    assert (health.status_code, health.json()) == (200, {"status": "ok"})
    assert foreign.status_code == 421


async def test_store_is_created_lazily_once(seed_store: LocalJsonStore) -> None:
    """Covers: NFR-07 (VAL-I03)."""
    created: list[Store] = []

    def factory() -> Store:
        created.append(seed_store)
        return seed_store

    async with mcp_session(factory) as session:
        await session.list_tools()
        assert created == []
        await session.call_tool("get_welder_roster", {})
        await session.call_tool("get_permits", {"zone": "DOCK-1"})

    assert created == [seed_store]


def test_run_tool_maps_errors_to_is_error_results(seed_store: LocalJsonStore, failing_store: Store) -> None:
    """Covers: SEC-08 (VAL-U14)."""
    ok = run_tool(seed_store, "get_welder_roster", {"crew": "TRAINEES"})
    not_found = run_tool(seed_store, "get_mes_progress", {"hullId": "H-9999"})
    internal = run_tool(failing_store, "get_hull_schedule", {"hullId": "H-2601"})

    assert not ok.is_error and len(payload(ok)["welders"]) == 2
    assert not_found.is_error and payload(not_found)["error"] == "NOT_FOUND"
    assert internal.is_error and "secret" not in internal.content[0].text
