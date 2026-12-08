"""Design-Change Impact Agent over A2A (06 §8.2): impact deltas, wire format, agent card, contract errors."""

from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from a2a.utils.errors import InvalidParamsError
from shipyard_common import impact
from shipyard_common.config import get_settings
from shipyard_common.contracts import ErrorResponse, ImpactDelta

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
BASE_URL = "http://design-agent.test"
HULL = "H-2601"
EXPECTED_ITEMS = {
    "CO-117": [("A01", 7, "NONE"), ("A05", 3, "DOCK-1"), ("A10", 8, "QUAY-1")],
    "CO-118": [("A05", 2, "DOCK-1"), ("A10", 4, "QUAY-1")],
    "CO-119": [("A11", 2, "QUAY-1")],
}
EXPECTED_CARD = {
    "name": "design-change-impact-agent",
    "description": (
        "Derives the impact delta of a design change order inside the client enclave. "
        "Only activity IDs, duration deltas and dock needs leave the enclave."
    ),
    "version": "1.0.0",
    "supportedInterfaces": [{"url": f"{BASE_URL}/", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
    "provider": {
        "organization": "Smart Shipyard demo (synthetic)",
        "url": "https://github.com/Yuichi-Ikeda/AMA_Case11_Smart_Shipyard",
    },
    "capabilities": {"streaming": False, "pushNotifications": False},
    "securitySchemes": {
        "entra": {
            "httpAuthSecurityScheme": {
                "scheme": "Bearer",
                "bearerFormat": "JWT",
                "description": "Microsoft Entra token for api://shipyard-enclave with app role Impact.Read",
            }
        }
    },
    "securityRequirements": [{"schemes": {"entra": {}}}],
    "defaultInputModes": ["application/json"],
    "defaultOutputModes": ["application/json"],
    "skills": [
        {
            "id": "impact-delta",
            "name": "Impact delta",
            "description": "Returns the ImpactDelta for a change order and hull.",
            "tags": ["design-change", "impact"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        }
    ],
}
SendA2A = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def expected_delta(change_order_id: str) -> dict[str, Any]:
    return {
        "changeOrderId": change_order_id,
        "hullId": HULL,
        "items": [
            {"activityId": activity, "durationDeltaDays": days, "dockNeed": dock}
            for activity, days, dock in EXPECTED_ITEMS[change_order_id]
        ],
    }


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("change_order_id", ["CO-117", "CO-118", "CO-119"])
async def test_impact_delta_over_a2a(send_a2a: SendA2A, change_order_id: str) -> None:
    """Covers: FR-02, FR-22, SEC-05 (VAL-U01, VAL-U13, VAL-I01)."""
    reply = await send_a2a({"changeOrderId": change_order_id, "hullId": HULL})

    assert reply == expected_delta(change_order_id)
    # The Orchestrator's check (06 §8.2): the reply validates as ImpactDelta (extra="forbid") with integer days.
    assert ImpactDelta.model_validate(reply).dump() == expected_delta(change_order_id)
    assert all(float(item["durationDeltaDays"]).is_integer() for item in reply["items"])


@pytest.mark.parametrize("change_order_id", ["CO-117", "CO-118", "CO-119"])
async def test_reply_is_the_shared_derivation(send_a2a: SendA2A, change_order_id: str) -> None:
    """Covers: FR-02, NFR-02 (VAL-U07, VAL-U01)."""
    enclave = DATA_DIR / "enclave"
    change_order = _read(enclave / "change-orders" / f"{change_order_id}.json")
    extracts = [_read(enclave / reference) for reference in change_order["designExtracts"]]
    direct = impact.derive_delta(change_order, extracts, _read(enclave / "work-type-map.json"))

    first = await send_a2a({"changeOrderId": change_order_id, "hullId": HULL})
    second = await send_a2a({"changeOrderId": change_order_id, "hullId": HULL})

    assert first == second == direct.dump()


@pytest.mark.parametrize("headers", [{"A2A-Version": "1.0"}, {}], ids=["version-header", "no-version-header"])
async def test_raw_jsonrpc_wire_format(
    http: httpx.AsyncClient, rpc_body: Callable[..., dict[str, Any]], headers: dict[str, str]
) -> None:
    """Covers: FR-02, SEC-05 (VAL-I01, VAL-U01)."""
    response = await http.post("/", json=rpc_body({"changeOrderId": "CO-117", "hullId": HULL}), headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == "req-1"
    assert "error" not in body
    assert set(body["result"]) == {"message"}  # a direct agent message, not a task
    message = body["result"]["message"]
    assert message["role"] == "ROLE_AGENT"
    assert message["messageId"]
    assert len(message["parts"]) == 1
    assert set(message["parts"][0]) == {"data", "mediaType"}
    assert message["parts"][0]["mediaType"] == "application/json"
    assert message["parts"][0]["data"] == expected_delta("CO-117")


async def test_only_the_delta_leaves_the_enclave(
    http: httpx.AsyncClient,
    rpc_body: Callable[..., dict[str, Any]],
    agent_env: Path,
    drain: Callable[[], Awaitable[None]],
) -> None:
    """Covers: FR-02, SEC-05 (VAL-U01, VAL-U13)."""
    change_order = _read(DATA_DIR / "enclave" / "change-orders" / "CO-117.json")
    extracts = [_read(DATA_DIR / "enclave" / reference) for reference in change_order["designExtracts"]]

    response = await http.post("/", json=rpc_body({"changeOrderId": "CO-117", "hullId": HULL}))
    await drain()

    data = response.json()["result"]["message"]["parts"][0]["data"]
    assert set(data) == {"changeOrderId", "hullId", "items"}
    assert all(set(item) == {"activityId", "durationDeltaDays", "dockNeed"} for item in data["items"])
    enclave_texts = [change_order[key] for key in ("title", "description", "issuedBy", "confidentiality")]
    enclave_texts += [extract["drawing"] for extract in extracts]
    for text in enclave_texts:
        assert text not in response.text
    # The human-readable change summary is written inside the enclave instead.
    summaries = list((agent_env / "enclave" / "impact-summaries" / "CO-117").glob("*.md"))
    assert len(summaries) == 1
    assert change_order["title"] in summaries[0].read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("data", "parts", "message"),
    [
        ({"changeOrderId": "CO-999", "hullId": HULL}, None, "unknown change order"),
        ({"changeOrderId": "CO-117", "hullId": "H-9999"}, None, "hullId H-9999 does not match change order CO-117"),
        (
            {"changeOrderId": "CO-117", "hullId": HULL, "notes": "x"},
            None,
            "invalid ImpactRequest: notes: Extra inputs are not permitted",
        ),
        ({"changeOrderId": "CO-117"}, None, "invalid ImpactRequest: hullId: Field required"),
        ({"changeOrderId": "co-117", "hullId": HULL}, None, "invalid ImpactRequest: changeOrderId: String should"),
        ({"changeOrderId": "../CO-117", "hullId": HULL}, None, "invalid ImpactRequest: changeOrderId: String should"),
        (["CO-117", HULL], None, "the data part must be a JSON object"),
        (None, [{"text": "CO-117 for H-2601", "mediaType": "text/plain"}], "exactly one data part is required"),
        (None, [], "exactly one data part is required"),
        (
            None,
            [
                {"data": {"changeOrderId": "CO-117", "hullId": HULL}, "mediaType": "application/json"},
                {"data": {"changeOrderId": "CO-118", "hullId": HULL}, "mediaType": "application/json"},
            ],
            "exactly one data part is required",
        ),
    ],
    ids=[
        "unknown-change-order",
        "hull-mismatch",
        "extra-field",
        "missing-field",
        "bad-pattern",
        "path-traversal",
        "not-an-object",
        "text-part",
        "no-part",
        "two-data-parts",
    ],
)
async def test_invalid_params(
    http: httpx.AsyncClient,
    rpc_body: Callable[..., dict[str, Any]],
    caplog: pytest.LogCaptureFixture,
    data: Any,
    parts: list[Any] | None,
    message: str,
) -> None:
    """Covers: FR-02, SEC-05 (VAL-U01, VAL-U13)."""
    caplog.set_level(logging.INFO)
    response = await http.post("/", json=rpc_body(data, parts=parts), headers={"A2A-Version": "1.0"})

    assert response.status_code == 200
    body = response.json()
    assert "result" not in body
    assert body["error"]["code"] == -32602
    assert body["error"]["message"].startswith(message)
    # Answered by the pre-check: no executor failure (and no traceback) is logged.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"changeOrderId": "CO-999", "hullId": HULL}, "unknown change order"),
        ({"changeOrderId": "CO-118", "hullId": "H-2602"}, "hullId H-2602 does not match change order CO-118"),
        ({"changeOrderId": "CO-117", "hullId": HULL, "extra": True}, "invalid ImpactRequest: extra"),
    ],
    ids=["unknown-change-order", "hull-mismatch", "extra-field"],
)
async def test_invalid_params_reach_the_client(send_a2a: SendA2A, data: dict[str, Any], message: str) -> None:
    """Covers: FR-02, SEC-05 (VAL-I01, VAL-U13)."""
    with pytest.raises(InvalidParamsError) as raised:
        await send_a2a(data)

    assert message in str(raised.value)


async def test_agent_card(http: httpx.AsyncClient) -> None:
    """Covers: FR-02, SEC-09 (VAL-I01, VAL-C02)."""
    response = await http.get("/.well-known/agent-card.json")

    assert response.status_code == 200
    assert response.json() == EXPECTED_CARD


async def test_healthz_and_unknown_route(http: httpx.AsyncClient) -> None:
    """Covers: NFR-04, NFR-09 (VAL-C01, VAL-S02)."""
    health = await http.get("/healthz")
    missing = await http.get("/does-not-exist")

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert missing.status_code == 404
    assert ErrorResponse.model_validate(missing.json()).error == "NOT_FOUND"


@pytest.fixture
def broken_enclave(agent_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of data/enclave whose files the test can damage."""
    data_dir = tmp_path / "data"
    shutil.copytree(DATA_DIR / "enclave", data_dir / "enclave")
    monkeypatch.setenv("SHIPYARD_DATA_DIR", str(data_dir))
    get_settings.cache_clear()
    return data_dir / "enclave"


@pytest.mark.parametrize("damage", ["invalid-json", "escaping-reference", "missing-extract"])
async def test_unusable_enclave_data_is_an_internal_error(
    broken_enclave: Path,
    make_app: Callable[..., Any],
    rpc_body: Callable[..., dict[str, Any]],
    drain: Callable[[], Awaitable[None]],
    damage: str,
) -> None:
    """Covers: SEC-05, NFR-03 (VAL-U13, VAL-C04)."""
    change_order_path = broken_enclave / "change-orders" / "CO-117.json"
    change_order = _read(change_order_path)
    if damage == "invalid-json":
        (broken_enclave / "design-extracts" / "DX-117-02.json").write_text("{not json", encoding="utf-8")
    elif damage == "escaping-reference":
        change_order["designExtracts"] = ["design-extracts/../change-orders/CO-118.json"]
        change_order_path.write_text(json.dumps(change_order), encoding="utf-8")
    else:
        (broken_enclave / "design-extracts" / "DX-117-01.json").unlink()
    app = make_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as client:
        response = await client.post("/", json=rpc_body({"changeOrderId": "CO-117", "hullId": HULL}))

    error = response.json()["error"]
    assert error["code"] == -32603
    assert "CO-117" in error["message"] or "DX-117-02" in error["message"]
    assert change_order["title"] not in response.text
