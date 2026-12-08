"""Yard tools (component C10): read-only MCP tools over the simulated MES, 4D plan, PTW and welder roster.

``tools`` holds the tool logic as plain functions. ``function_app.py`` (Azure Functions MCP extension) and
``local_server`` (``mcp`` ``MCPServer``, local multi-process mode) expose the same tools; the Orchestrator calls
``tools`` directly in in-process mode (Specification/06-interfaces.md section 5).
"""

SERVER_NAME = "shipyard-yard-tools"
SERVER_VERSION = "1.0.0"
SERVER_INSTRUCTIONS = (
    "Read-only shipyard data tools: hull schedule, MES progress, work packages and contracts, permits to work, "
    "the pseudonymised welder roster and the contract-envelope offer check. No tool changes any data. "
    'Errors are returned as {"error": "<code>", "message": "..."}.'
)
