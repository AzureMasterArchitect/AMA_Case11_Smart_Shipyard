"""Local MCP server of the yard tools for the multi-process mode (Specification/06-interfaces.md section 5).

Start from the repository root (``PYTHONPATH=src/shared:src/yard_tools``)::

    python -m uvicorn yard_tools.local_server:app --host 127.0.0.1 --port 8084

The streamable HTTP endpoint is ``http://127.0.0.1:8084/runtime/webhooks/mcp``, the same path as the Azure Functions
MCP extension, and ``GET /api/health`` returns ``{"status": "ok"}``. The local server has no authentication (local
development only) and accepts only loopback ``Host`` headers (DNS-rebinding protection of the ``mcp`` package).

This module needs the development dependencies (``mcp``, ``starlette``); it is excluded from the function app
package by ``.funcignore``.
"""

import inspect
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools import Tool
from mcp.types import CallToolResult, TextContent
from shipyard_common import telemetry
from shipyard_common.store import Store, get_store
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from yard_tools import SERVER_INSTRUCTIONS, SERVER_NAME, SERVER_VERSION
from yard_tools.tools import TOOL_SPECS, ToolError, ToolSpec, call_tool

MCP_PATH = "/runtime/webhooks/mcp"
HEALTH_PATH = "/api/health"
SERVICE_NAME = "yard-tools"

log = logging.getLogger(__name__)
# The MCP SDK logs the end of every stateless request at INFO ("Terminating session: None").
logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)

StoreFactory = Callable[[], Store]


def _text_result(payload: dict[str, Any], *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload))], is_error=is_error)


def run_tool(store: Store, name: str, arguments: dict[str, Any]) -> CallToolResult:
    """Runs a tool and maps ``ToolError`` and unexpected failures to ``isError`` results."""
    try:
        return _text_result(call_tool(store, name, arguments))
    except ToolError as exc:
        return _text_result(exc.to_dict(), is_error=True)
    except Exception:
        log.exception("Yard tool %s failed", name)
        return _text_result({"error": "INTERNAL", "message": f"Tool {name} failed unexpectedly."}, is_error=True)


def _make_tool(spec: ToolSpec, store_provider: StoreFactory) -> Tool:
    def handler(**kwargs: Any) -> CallToolResult:
        # The SDK passes every declared argument (None when absent); absent and null mean the same here.
        arguments = {name: value for name, value in kwargs.items() if value is not None}
        return run_tool(store_provider(), spec.name, arguments)

    handler.__name__ = spec.name
    handler.__doc__ = spec.description
    # Every argument is passed through untyped, so tools.py validates them and reports INVALID_REQUEST itself.
    handler.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [
            inspect.Parameter(prop.name, inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Any)
            for prop in spec.properties
        ],
        return_annotation=CallToolResult,
    )
    tool = Tool.from_function(handler, name=spec.name, description=spec.description, structured_output=False)
    return tool.model_copy(update={"parameters": spec.input_schema()})


def _lazy_store(factory: StoreFactory) -> StoreFactory:
    lock = threading.Lock()
    holder: list[Store] = []

    def provider() -> Store:
        with lock:
            if not holder:
                holder.append(factory())
            return holder[0]

    return provider


def create_server(store_factory: StoreFactory | None = None) -> MCPServer:
    """MCP server with the six yard tools; the store is created on the first tool call."""
    provider = _lazy_store(store_factory or get_store)
    server: MCPServer = MCPServer(
        SERVER_NAME,
        instructions=SERVER_INSTRUCTIONS,
        version=SERVER_VERSION,
        tools=[_make_tool(spec, provider) for spec in TOOL_SPECS],
    )

    @server.custom_route(HEALTH_PATH, methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return server


def create_app(store_factory: StoreFactory | None = None) -> Starlette:
    """ASGI app: stateless streamable HTTP with JSON responses at ``/runtime/webhooks/mcp``.

    The app's lifespan runs the MCP session manager, which can run only once; create a new app per test.
    """
    telemetry.configure(SERVICE_NAME)
    return create_server(store_factory).streamable_http_app(
        streamable_http_path=MCP_PATH, stateless_http=True, json_response=True
    )


app = create_app()
