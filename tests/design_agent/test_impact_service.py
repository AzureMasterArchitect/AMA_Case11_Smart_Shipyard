"""In-process impact API, enclave change summary and enclave storage of the Design-Change Impact Agent."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest
from azure.core.credentials import AccessToken
from azure.core.exceptions import ResourceNotFoundError
from shipyard_common.config import Settings, get_settings
from shipyard_common.contracts import ImpactDelta, ImpactRequest
from shipyard_design_agent import enclave_store, summary
from shipyard_design_agent.impact_service import EnclaveDataError, ImpactError, derive_impact, load_change_order

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
HULL = "H-2601"
OPENAI_ENDPOINT = "https://enclave-foundry.test/"
BLOB_ENDPOINT = "https://stenctest.blob.core.windows.net/"
SUMMARY_NAME = re.compile(r"^\d{8}T\d{6}Z\.md$")
EXPECTED_ITEMS = {
    "CO-117": [("A01", 7, "NONE"), ("A05", 3, "DOCK-1"), ("A10", 8, "QUAY-1")],
    "CO-118": [("A05", 2, "DOCK-1"), ("A10", 4, "QUAY-1")],
    "CO-119": [("A11", 2, "QUAY-1")],
}
Drain = Callable[[], Awaitable[None]]


def impact_request_for(change_order_id: str, hull_id: str = HULL) -> ImpactRequest:
    return ImpactRequest.model_validate({"changeOrderId": change_order_id, "hullId": hull_id})


def expected_delta(change_order_id: str) -> dict[str, Any]:
    return {
        "changeOrderId": change_order_id,
        "hullId": HULL,
        "items": [
            {"activityId": activity, "durationDeltaDays": days, "dockNeed": dock}
            for activity, days, dock in EXPECTED_ITEMS[change_order_id]
        ],
    }


def summaries(state_dir: Path, change_order_id: str) -> list[Path]:
    return sorted((state_dir / "enclave" / "impact-summaries" / change_order_id).glob("*.md"))


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def co117_facts() -> dict[str, Any]:
    change_order = _read(DATA_DIR / "enclave" / "change-orders" / "CO-117.json")
    extracts = [_read(DATA_DIR / "enclave" / reference) for reference in change_order["designExtracts"]]
    return summary.summary_facts(change_order, extracts, ImpactDelta.model_validate(expected_delta("CO-117")))


@pytest.fixture
async def model_clients() -> Any:
    """Drops the cached summary agents after the test (they may wrap a mocked transport)."""
    yield
    await summary.close_model_clients()


@pytest.fixture
def online_env(agent_env: Path, monkeypatch: pytest.MonkeyPatch, model_clients: Any) -> Path:
    """``LLM_MODE=online`` with the enclave endpoint set in the environment, as in Azure (08 §7)."""
    monkeypatch.setenv("LLM_MODE", "online")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", OPENAI_ENDPOINT)
    monkeypatch.setenv("SMALL_MODEL_DEPLOYMENT", "small")
    get_settings.cache_clear()
    return agent_env


@pytest.mark.parametrize("change_order_id", ["CO-117", "CO-118", "CO-119"])
async def test_derive_impact_in_process(
    agent_env: Path, drain: Drain, caplog: pytest.LogCaptureFixture, change_order_id: str
) -> None:
    """Covers: FR-02, FR-22, SEC-05 (VAL-U01, VAL-U13)."""
    caplog.set_level(logging.INFO)
    delta = await derive_impact(impact_request_for(change_order_id), get_settings())
    await drain()

    assert isinstance(delta, ImpactDelta)
    assert delta.dump() == expected_delta(change_order_id)
    # Logs carry IDs only, never enclave text.
    title = _read(DATA_DIR / "enclave" / "change-orders" / f"{change_order_id}.json")["title"]
    assert all(title not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    ("impact_request", "message"),
    [
        (impact_request_for("CO-999"), "unknown change order"),
        (impact_request_for("CO-117", "H-2602"), "hullId H-2602 does not match change order CO-117"),
    ],
    ids=["unknown-change-order", "hull-mismatch"],
)
async def test_derive_impact_errors(agent_env: Path, drain: Drain, impact_request: ImpactRequest, message: str) -> None:
    """Covers: FR-02, SEC-05 (VAL-U13)."""
    with pytest.raises(ImpactError) as raised:
        await derive_impact(impact_request, get_settings())
    await drain()

    assert str(raised.value) == raised.value.message == message
    assert not isinstance(raised.value, EnclaveDataError)
    assert not (agent_env / "enclave").exists()


async def test_enclave_data_errors_are_impact_errors(
    agent_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers: FR-02, NFR-03 (VAL-U13, VAL-C04)."""
    enclave = tmp_path / "data" / "enclave"
    (enclave / "change-orders").mkdir(parents=True)
    (enclave / "change-orders" / "CO-117.json").write_text("[]", encoding="utf-8")
    monkeypatch.setenv("SHIPYARD_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()

    with pytest.raises(ImpactError) as raised:  # the Orchestrator's in-process mode catches ImpactError
        await derive_impact(impact_request_for("CO-117"), get_settings())

    assert isinstance(raised.value, EnclaveDataError)
    assert str(raised.value) == "Change order CO-117 is malformed"


async def test_load_change_order(agent_env: Path) -> None:
    """Covers: FR-02 (VAL-U13)."""
    change_order = await load_change_order(impact_request_for("CO-118"))

    assert change_order["changeOrderId"] == "CO-118"
    assert change_order["designExtracts"] == ["design-extracts/DX-118-01.json"]


async def test_summary_stays_in_the_enclave(agent_env: Path, drain: Drain) -> None:
    """Covers: SEC-05, NFR-02 (VAL-U01, VAL-U07)."""
    delta = await derive_impact(impact_request_for("CO-117"), get_settings())
    await drain()

    files = summaries(agent_env, "CO-117")
    assert len(files) == 1
    assert SUMMARY_NAME.match(files[0].name)
    text = files[0].read_text(encoding="utf-8")
    assert text == summary.template_summary(co117_facts())
    assert "**Dual-fuel (LNG-ready) main engine preparation**" in text
    assert "| A01 | +7 | NONE |" in text
    assert "| A10 | +8 | QUAY-1 |" in text
    assert "Dual-fuel" not in json.dumps(delta.dump())


async def test_no_summary_when_not_requested(agent_env: Path, drain: Drain) -> None:
    """Covers: SEC-05 (VAL-U01)."""
    await derive_impact(impact_request_for("CO-118"), get_settings(), summarize=False)
    await drain()

    assert summaries(agent_env, "CO-118") == []


def test_template_summary_is_deterministic() -> None:
    """Covers: NFR-02 (VAL-U07)."""
    first = summary.template_summary(co117_facts())

    assert first == summary.template_summary(co117_facts())
    assert first.startswith("# Change summary CO-117 (hull H-2601)\n")


async def test_summary_failure_does_not_fail_the_request(
    agent_env: Path, drain: Drain, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers: NFR-03, SEC-05 (VAL-C04, VAL-U01)."""

    async def broken_write(self: Any, change_order_id: str, name: str, text: str) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(enclave_store.LocalEnclaveStore, "write_summary", broken_write)
    caplog.set_level(logging.INFO)

    delta = await derive_impact(impact_request_for("CO-117"), get_settings())
    await drain()

    assert delta.dump() == expected_delta("CO-117")
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "shipyard.design_agent" and record.levelno >= logging.WARNING
    ]
    assert warnings == ["Change summary for CO-117 / H-2601 was not written (OSError)"]


class FakeAgent:
    def __init__(self, text: str | None = None, *, error: Exception | None = None, delay: float = 0.0) -> None:
        self.text, self.error, self.delay = text, error, delay
        self.inputs: list[str] = []

    async def run(self, facts_json: str) -> Any:
        self.inputs.append(facts_json)
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return type("Response", (), {"text": self.text})()


async def test_online_summary_uses_the_model_text(
    online_env: Path, drain: Drain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers: SEC-05, NFR-02 (VAL-U01, VAL-U08)."""
    agent = FakeAgent("# CO-117\nLNG-ready preparation: A01 +7 days, A05 +3 days, A10 +8 days.")
    monkeypatch.setattr(summary, "_summary_agent", lambda settings: agent)

    delta = await derive_impact(impact_request_for("CO-117"), get_settings())
    await drain()

    assert delta.dump() == expected_delta("CO-117")  # numbers do not depend on the model
    assert json.loads(agent.inputs[0]) == co117_facts()
    assert summaries(online_env, "CO-117")[0].read_text(encoding="utf-8") == agent.text


@pytest.mark.parametrize(
    ("agent", "reason"),
    [
        (FakeAgent(error=RuntimeError("content filter")), "error"),
        (FakeAgent("late", delay=5.0), "timeout"),
        (FakeAgent("   "), "empty"),
        (FakeAgent("x" * (summary.SUMMARY_MAX_CHARS + 1)), "too_long"),
    ],
    ids=["error", "timeout", "empty", "too-long"],
)
async def test_online_summary_falls_back_to_the_template(
    online_env: Path,
    drain: Drain,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    agent: FakeAgent,
    reason: str,
) -> None:
    """Covers: NFR-03, SEC-07 (VAL-C04, VAL-U04)."""
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "0.1")
    get_settings.cache_clear()
    monkeypatch.setattr(summary, "_summary_agent", lambda settings: agent)
    caplog.set_level(logging.INFO)

    await derive_impact(impact_request_for("CO-117"), get_settings())
    await drain()

    assert summaries(online_env, "CO-117")[0].read_text(encoding="utf-8") == summary.template_summary(co117_facts())
    assert f"Change summary for CO-117 uses the template ({reason})" in caplog.messages


class FakeCredential:
    def __init__(self) -> None:
        self.scopes: list[tuple[str, ...]] = []

    async def get_token(self, *scopes: str, **kwargs: Any) -> AccessToken:
        self.scopes.append(scopes)
        return AccessToken("enclave-test-token", int(time.time()) + 3600)

    async def close(self) -> None:
        return None


@pytest.fixture
def model_endpoint(online_env: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The real Agent Framework client against a mocked enclave endpoint; records requests and credential calls."""
    state: dict[str, Any] = {"requests": [], "status": 200, "credential": FakeCredential()}

    def handler(model_request: httpx2.Request) -> httpx2.Response:
        state["requests"].append(model_request)
        if state["status"] != 200:
            return httpx2.Response(state["status"], json={"error": {"code": "content_filter", "message": "x"}})
        content = "# CO-117 summary\nA01 +7, A05 +3, A10 +8."
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1,
                "model": "small",
                "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
        )

    http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(openai, "AsyncOpenAI", functools.partial(openai.AsyncOpenAI, http_client=http_client))
    monkeypatch.setattr(summary, "agent_credential", lambda: state["credential"])
    yield state


async def test_online_summary_calls_the_enclave_small_model(model_endpoint: dict[str, Any]) -> None:
    """Covers: SEC-05, SEC-01 (VAL-U01, VAL-S01)."""
    text = await summary.summary_text(co117_facts(), get_settings())

    assert text == "# CO-117 summary\nA01 +7, A05 +3, A10 +8."
    [model_request] = model_endpoint["requests"]
    # Azure OpenAI v1 surface of the enclave endpoint, Entra token, no api-version, no key (07 §8).
    assert str(model_request.url) == f"{OPENAI_ENDPOINT}openai/v1/chat/completions"
    assert model_request.headers["authorization"] == "Bearer enclave-test-token"
    assert "api-key" not in model_request.headers
    assert model_endpoint["credential"].scopes == [("https://cognitiveservices.azure.com/.default",)]
    body = json.loads(model_request.content)
    assert body["model"] == "small"
    assert body["max_completion_tokens"] == 1500
    assert body["reasoning_effort"] == "low"
    assert "temperature" not in body
    assert json.loads(body["messages"][-1]["content"]) == co117_facts()


async def test_online_summary_model_error_uses_the_template(model_endpoint: dict[str, Any]) -> None:
    """Covers: NFR-03, SEC-07 (VAL-C04, VAL-U04)."""
    model_endpoint["status"] = 400

    text = await summary.summary_text(co117_facts(), get_settings())

    assert text == summary.template_summary(co117_facts())
    assert len(model_endpoint["requests"]) == 1


@pytest.mark.parametrize(
    "name", ["../CO-117.json", "a/b.json", "", ".hidden", "CO-117..json", "x" * 129, "CO 117.json", "CO-117.json\n"]
)
def test_unsafe_blob_names_are_rejected(name: str) -> None:
    """Covers: SEC-05 (VAL-U13)."""
    assert not enclave_store.is_safe_name(name)
    with pytest.raises(ValueError, match="Unsupported"):
        enclave_store.summary_location("CO-117", name)


async def test_local_store_reads_only_known_containers(agent_env: Path) -> None:
    """Covers: SEC-05 (VAL-U13)."""
    store = enclave_store.LocalEnclaveStore(DATA_DIR / "enclave", agent_env)

    assert (await store.read_json("reference", "work-type-map.json")) == _read(
        DATA_DIR / "enclave" / "work-type-map.json"
    )
    assert await store.read_json("change-orders", "CO-404.json") is None
    for container, blob in [("seed", "activities.json"), ("impact-summaries", "x.md"), ("reference", "../x.json")]:
        with pytest.raises(ValueError, match="Unsupported"):
            await store.read_json(container, blob)


class FakeBlobService:
    """The async BlobServiceClient surface used by AzureEnclaveStore, over the postprovision upload layout."""

    def __init__(self) -> None:
        enclave = DATA_DIR / "enclave"
        self.blobs = {
            (path.relative_to(enclave).parts[0], path.name): path.read_bytes() for path in enclave.glob("*/*.json")
        }
        self.blobs[("reference", "work-type-map.json")] = (enclave / "work-type-map.json").read_bytes()
        self.reads: list[tuple[str, str]] = []
        self.uploads: list[dict[str, Any]] = []

    def get_blob_client(self, container: str, blob: str) -> FakeBlob:
        return FakeBlob(self, container, blob)


class FakeBlob:
    def __init__(self, service: FakeBlobService, container: str, blob: str) -> None:
        self.service, self.container, self.blob = service, container, blob

    async def download_blob(self) -> Any:
        self.service.reads.append((self.container, self.blob))
        if (self.container, self.blob) not in self.service.blobs:
            raise ResourceNotFoundError("The specified blob does not exist.")
        content = self.service.blobs[(self.container, self.blob)]

        class Downloader:
            async def readall(self) -> bytes:
                return content

        return Downloader()

    async def upload_blob(self, data: bytes, *, overwrite: bool, content_settings: Any) -> None:
        self.service.uploads.append(
            {
                "container": self.container,
                "blob": self.blob,
                "data": data,
                "overwrite": overwrite,
                "contentType": content_settings.content_type,
            }
        )


@pytest.fixture
def azure_settings(agent_env: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Settings, FakeBlobService]:
    service = FakeBlobService()
    store = enclave_store.AzureEnclaveStore.__new__(enclave_store.AzureEnclaveStore)
    store._client = service
    monkeypatch.setitem(enclave_store._azure_stores, BLOB_ENDPOINT, store)
    settings = dataclasses.replace(get_settings(), data_backend="azure", enclave_blob_endpoint=BLOB_ENDPOINT)
    return settings, service


async def test_azure_store_uses_the_enclave_blob_layout(
    azure_settings: tuple[Settings, FakeBlobService], drain: Drain
) -> None:
    """Covers: SEC-05, DATA-01 (VAL-U01, VAL-C01)."""
    settings, service = azure_settings

    delta = await derive_impact(impact_request_for("CO-117"), settings)
    await drain()

    assert delta.dump() == expected_delta("CO-117")
    assert service.reads == [
        ("change-orders", "CO-117.json"),
        ("design-extracts", "DX-117-01.json"),
        ("design-extracts", "DX-117-02.json"),
        ("reference", "work-type-map.json"),
    ]
    [upload] = service.uploads
    assert upload["container"] == "impact-summaries"
    change_order_id, name = upload["blob"].split("/")
    assert change_order_id == "CO-117"
    assert SUMMARY_NAME.match(name)
    assert upload["overwrite"] is True
    assert upload["contentType"] == "text/markdown; charset=utf-8"
    assert upload["data"].decode("utf-8") == summary.template_summary(co117_facts())


async def test_azure_store_unknown_change_order(azure_settings: tuple[Settings, FakeBlobService], drain: Drain) -> None:
    """Covers: FR-02, SEC-05 (VAL-U13)."""
    settings, service = azure_settings

    with pytest.raises(ImpactError, match="unknown change order"):
        await derive_impact(impact_request_for("CO-120"), settings)
    await drain()

    assert service.reads == [("change-orders", "CO-120.json")]
    assert service.uploads == []
