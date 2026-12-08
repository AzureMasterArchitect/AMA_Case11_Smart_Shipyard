"""Partner boundary allowlist (SEC-06), mirrored by the API Management inbound policy.

Only allow-listed work-package fields may leave the control tower. ``violations`` returns the
disallowed JSON paths of an A2A JSON-RPC request body; an empty list means the request may pass.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

ALLOWLIST_PATH = Path(__file__).parent / "data" / "wp_allowlist.json"


@lru_cache(maxsize=1)
def allowlist() -> dict[str, Any]:
    return json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))


def _extra(obj: dict[str, Any], allowed: list[str], path: str) -> list[str]:
    return [f"{path}.{key}" for key in sorted(obj) if key not in allowed]


def violations(body: Any, body_bytes: int | None = None) -> list[str]:
    rules = allowlist()
    if body_bytes is not None and body_bytes > rules["maxBodyBytes"]:
        return ["$ (body too large)"]
    if not isinstance(body, dict):
        return ["$ (not a JSON object)"]
    found = _extra(body, rules["jsonRpcFields"], "$")
    method = body.get("method")
    if method not in rules["jsonRpcMethods"]:
        found.append(f"$.method ({method})")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        return found + ["$.params (not an object)"]
    found += _extra(params, rules["paramsFields"], "$.params")
    message = params.get("message")
    if message is None:
        return found
    if not isinstance(message, dict):
        return found + ["$.params.message (not an object)"]
    found += _extra(message, rules["messageFields"], "$.params.message")
    for i, part in enumerate(message.get("parts") or []):
        path = f"$.params.message.parts[{i}]"
        if not isinstance(part, dict) or "data" not in part:
            found.append(f"{path} (only data parts are allowed)")
            continue
        found += _extra(part, rules["partFields"], path)
        data = part["data"]
        if not isinstance(data, dict):
            found.append(f"{path}.data (not an object)")
            continue
        found += _extra(data, rules["workPackageRequestFields"], f"{path}.data")
        if isinstance(data.get("window"), dict):
            found += _extra(data["window"], rules["windowFields"], f"{path}.data.window")
        if isinstance(data.get("quantities"), dict):
            found += _extra(data["quantities"], rules["quantityKeys"], f"{path}.data.quantities")
    return found
