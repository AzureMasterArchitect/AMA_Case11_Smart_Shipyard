"""Unit tests of ``infra/hooks/hooklib.py``: pure helpers and the REST client, offline (DEP-03, DATA-01)."""

from __future__ import annotations

import base64
import json
import re
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from tests.infra.support import INFRA_DIR, FakeCredential, FakeToken, make_jwt

# ---------------------------------------------------------------------------------------------------------------------
# Enclave documents and AI Search
# ---------------------------------------------------------------------------------------------------------------------


def _bicep_string_list(path: Path, variable: str) -> list[str]:
    text = path.read_text(encoding="utf-8")
    block = re.search(rf"var {variable} = \[\n(?P<body>.*?)\n\]", text, re.DOTALL).group("body")
    return re.findall(r"'([^']+)'", block)


def test_enclave_blob_targets_mirror_the_storage_layout(hooklib: ModuleType) -> None:
    """Covers: DATA-01, SEC-05 (VAL-C01)."""
    targets = hooklib.enclave_blob_targets()
    containers = _bicep_string_list(INFRA_DIR / "modules" / "enclave" / "storage.bicep", "containerNames")
    assert {t.container for t in targets} <= set(containers)
    by_name = {f"{t.container}/{t.blob}": t for t in targets}
    assert by_name["reference/work-type-map.json"].path == hooklib.ENCLAVE_DIR / "work-type-map.json"
    for name in ("change-orders/CO-117.json", "change-orders/CO-118.json", "change-orders/CO-119.json"):
        assert name in by_name
    assert {t.blob for t in targets if t.container == "design-extracts"} == {
        "DX-117-01.json",
        "DX-117-02.json",
        "DX-118-01.json",
        "DX-119-01.json",
    }
    assert all(t.content_type == "application/json" for t in targets)
    change_order = json.loads(by_name["change-orders/CO-117.json"].path.read_text(encoding="utf-8"))
    for reference in change_order["designExtracts"]:
        assert reference in by_name, f"{reference} is referenced by CO-117 but not uploaded"


def test_enclave_blob_targets_skip_hidden_files_and_reject_loose_files(tmp_path: Path, hooklib: ModuleType) -> None:
    """Covers: DATA-01, SEC-05 (VAL-C01)."""
    (tmp_path / "change-orders" / "nested").mkdir(parents=True)
    (tmp_path / "change-orders" / "nested" / "CO-1.md").write_text("# CO-1")
    (tmp_path / "change-orders" / ".DS_Store").write_text("")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "secret.json").write_text("{}")
    (tmp_path / "work-type-map.json").write_text("{}")
    targets = hooklib.enclave_blob_targets(tmp_path)
    assert [(t.container, t.blob, t.content_type) for t in targets] == [
        ("change-orders", "nested/CO-1.md", "text/markdown; charset=utf-8"),
        ("reference", "work-type-map.json", "application/json"),
    ]
    (tmp_path / "notes.txt").write_text("loose")
    with pytest.raises(hooklib.HookError, match="notes.txt"):
        hooklib.enclave_blob_targets(tmp_path)


def test_knowledge_index_definition_matches_the_data_model(hooklib: ModuleType) -> None:
    """Covers: DATA-01 (VAL-C01)."""
    index = hooklib.knowledge_index_definition()
    assert index["name"] == "shipyard-knowledge"
    fields = {field["name"]: field for field in index["fields"]}
    assert list(fields) == ["id", "docType", "refId", "title", "content", "contractId", "subcontractorId", "topic"]
    assert all(field["type"] == "Edm.String" and field["retrievable"] for field in fields.values())
    assert [name for name, field in fields.items() if field["key"]] == ["id"]
    assert [name for name, field in fields.items() if field["searchable"]] == ["title", "content"]
    assert [name for name, field in fields.items() if field["facetable"]] == ["docType"]
    assert [name for name, field in fields.items() if field["filterable"]] == [
        "id",
        "docType",
        "refId",
        "contractId",
        "subcontractorId",
        "topic",
    ]
    semantic = index["semantic"]
    assert semantic["defaultConfiguration"] == "default"
    prioritized = semantic["configurations"][0]["prioritizedFields"]
    assert prioritized == {
        "titleField": {"fieldName": "title"},
        "prioritizedContentFields": [{"fieldName": "content"}],
    }
    pytest.importorskip("azure.search.documents")
    from azure.search.documents.indexes.models import SearchIndex

    model = SearchIndex(index)
    assert model.as_dict() == index, "the SDK model (create_or_update_index wraps the dict) keeps every setting"
    assert model.semantic_search.default_configuration_name == "default"
    assert model.semantic_search.configurations[0].prioritized_fields.title_field.field_name == "title"
    assert [field.name for field in model.fields if field.key] == ["id"]


def test_knowledge_documents_are_projected_onto_the_index(tmp_path: Path, hooklib: ModuleType) -> None:
    """Covers: DATA-01 (VAL-C01)."""
    documents = hooklib.knowledge_documents()
    assert len(documents) == 23
    assert len({d["id"] for d in documents}) == 23
    assert {d["docType"] for d in documents} == {"contract_clause", "hot_work_rule"}
    assert all(set(d) == set(hooklib.KNOWLEDGE_FIELDS) for d in documents)
    path = tmp_path / "knowledge.json"
    path.write_text(json.dumps({"id": "x"}))
    with pytest.raises(hooklib.HookError, match="JSON array"):
        hooklib.knowledge_documents(path)
    path.write_text(json.dumps([{"title": "no id"}]))
    with pytest.raises(hooklib.HookError, match="'id'"):
        hooklib.knowledge_documents(path)


# ---------------------------------------------------------------------------------------------------------------------
# REST client, retries and error classification
# ---------------------------------------------------------------------------------------------------------------------


def _client(hooklib: ModuleType, handler: Any, credential: Any = None, sleeps: list[float] | None = None) -> Any:
    record = sleeps if sleeps is not None else []
    return hooklib.RestClient(
        credential or FakeCredential(), transport=httpx.MockTransport(handler), sleep=record.append
    )


def test_rest_client_sends_bearer_tokens_retries_and_follows_pages(hooklib: ModuleType) -> None:
    """Covers: DEP-03 (VAL-C01)."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        if len(seen) == 2:
            return httpx.Response(503)
        if request.url.path == "/next":
            return httpx.Response(200, json={"value": [{"n": 3}]})
        return httpx.Response(
            200, json={"value": [{"n": 1}, {"n": 2}], "nextLink": "https://management.azure.com/next"}
        )

    credential = FakeCredential()
    sleeps: list[float] = []
    client = _client(hooklib, handler, credential, sleeps)
    assert client.list_all("/subscriptions/s/items", {"api-version": "2024-01-01"}) == [{"n": 1}, {"n": 2}, {"n": 3}]
    assert sleeps == [2.0, 10.0]
    assert seen[0].url.params["api-version"] == "2024-01-01"
    assert credential.calls == 1, "the token is cached while it is valid"
    assert credential.scopes == [("https://management.azure.com/.default",)]
    assert all(r.headers["Authorization"] == f"Bearer {credential.token_for_call(1)}" for r in seen)
    client.close()


def test_rest_client_refreshes_expiring_tokens(hooklib: ModuleType) -> None:
    """Covers: DEP-03 (VAL-C01)."""
    credential = FakeCredential(lifetime=120)
    client = _client(hooklib, lambda request: httpx.Response(200, json={}), credential)
    client.get_json("/a")
    client.get_json("/b")
    assert credential.calls == 2

    class Failing:
        def get_token(self, *scopes: str, **_: Any) -> FakeToken:
            raise RuntimeError("Please run 'azd auth login'")

    with pytest.raises(hooklib.HookError, match="azd auth login"):
        _client(hooklib, lambda request: httpx.Response(200), Failing()).get_json("/a")


def test_rest_client_reports_http_errors_and_network_failures(hooklib: ModuleType) -> None:
    """Covers: DEP-03 (VAL-C01)."""
    body = {"error": {"code": "AuthorizationFailed", "message": "no access"}}
    client = _client(hooklib, lambda request: httpx.Response(403, json=body))
    with pytest.raises(hooklib.HttpStatusError) as error:
        client.get_json("/subscriptions/s")
    assert error.value.status_code == 403
    assert "AuthorizationFailed: no access" in str(error.value)
    assert hooklib.is_retryable(error.value)

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("name resolution failed", request=request)

    sleeps: list[float] = []
    with pytest.raises(hooklib.HookError, match="network"):
        _client(hooklib, offline, sleeps=sleeps).get_json("/x")
    assert sleeps == [5.0, 10.0, 20.0]


def test_rest_client_waits_for_arm_operations(hooklib: ModuleType) -> None:
    """Covers: DEP-04, DATA-01 (VAL-C06)."""
    statuses = iter(["InProgress", "Succeeded"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            return httpx.Response(
                202, headers={"Azure-AsyncOperation": "https://management.azure.com/ops/1", "Retry-After": "1"}
            )
        return httpx.Response(200, json={"status": next(statuses)})

    sleeps: list[float] = []
    client = _client(hooklib, handler, sleeps=sleeps)
    client.wait_for_operation(client.request("PUT", "/rule", body={}))
    assert sleeps == [1.0, 5.0], "Retry-After of the PUT, then the default of a poll response without one"

    failing = _client(
        hooklib,
        lambda r: (
            httpx.Response(202, headers={"Azure-AsyncOperation": "https://management.azure.com/ops/2"})
            if r.method == "PUT"
            else httpx.Response(200, json={"status": "Failed"})
        ),
    )
    with pytest.raises(hooklib.HookError, match="Failed"):
        failing.wait_for_operation(failing.request("PUT", "/rule", body={}))

    locations = iter([202, 200])
    by_location = _client(
        hooklib,
        lambda r: (
            httpx.Response(202, headers={"Location": "https://management.azure.com/loc/1"})
            if r.method == "DELETE"
            else httpx.Response(next(locations))
        ),
    )
    by_location.wait_for_operation(by_location.request("DELETE", "/rule"))

    done = _client(hooklib, lambda r: pytest.fail("no polling for 200"))
    done.wait_for_operation(httpx.Response(200))


def test_retry_backs_off_on_retryable_errors_until_the_deadline(hooklib: ModuleType) -> None:
    """Covers: DATA-01, DEP-04 (VAL-C01)."""
    now = [0.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    forbidden = hooklib.HttpStatusError("PUT", "https://cosmos", 403, "role assignment not effective")
    outcomes: list[Any] = [forbidden, forbidden, "seeded"]

    def flaky() -> str:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    assert hooklib.retry("cosmos seed", flaky, sleep=sleep, clock=lambda: now[0]) == "seeded"
    assert sleeps == [10.0, 20.0]

    sleeps.clear()
    now[0] = 0.0

    def always_forbidden() -> str:
        raise forbidden

    with pytest.raises(hooklib.HttpStatusError):
        hooklib.retry("cosmos seed", always_forbidden, sleep=sleep, clock=lambda: now[0])
    assert sum(sleeps) == pytest.approx(hooklib.RETRY_TIMEOUT_SECONDS)
    assert max(sleeps) == 60.0

    sleeps.clear()

    def broken() -> str:
        raise ValueError("bad seed file")

    with pytest.raises(ValueError):
        hooklib.retry("cosmos seed", broken, sleep=sleep, clock=lambda: now[0])
    assert sleeps == []


def test_error_classification_for_rbac(hooklib: ModuleType) -> None:
    """Covers: DATA-01, DEP-04 (VAL-C01)."""

    class AzureCoreError(Exception):
        status_code = 403

    class ResponseError(Exception):
        response = httpx.Response(403)

    assert hooklib.is_retryable(AzureCoreError("Forbidden"))
    assert hooklib.is_retryable(ResponseError("Forbidden"))
    assert hooklib.is_retryable(hooklib.HttpStatusError("GET", "u", 403, "AuthorizationFailed"))
    assert not hooklib.is_retryable(hooklib.HttpStatusError("GET", "u", 404, "NotFound"))
    assert not hooklib.is_retryable(RuntimeError("Database 'shipyard-ledger' is not currently available. (40613)"))
    assert hooklib.short_error(RuntimeError("a\n  b " + "x" * 300), 20) == "a b " + "x" * 13 + "..."


def test_tenant_discovery_and_token_claims(hooklib: ModuleType) -> None:
    """Covers: DEP-03 (VAL-C01)."""
    tenant = str(uuid.uuid4())
    header = (
        f'Bearer authorization_uri="https://login.microsoftonline.com/{tenant}", '
        'error="invalid_token", error_description="The authentication failed because of missing \'Authorization\'"'
    )
    assert hooklib.tenant_from_challenge(header) == tenant
    assert hooklib.tenant_from_challenge(None) is None
    assert hooklib.tenant_from_challenge('Bearer realm=""') is None
    claims = {"oid": str(uuid.uuid4()), "tid": tenant, "idtyp": "app"}
    assert hooklib.token_claims(make_jwt(claims)) == claims
    assert hooklib.token_claims("opaque-token") == {}
    assert hooklib.token_claims("a.!!!.c") == {}
    assert hooklib.token_claims("a." + base64.urlsafe_b64encode(b"[1]").decode() + ".c") == {}


# ---------------------------------------------------------------------------------------------------------------------
# Settings, models, soft-deleted resources, texts
# ---------------------------------------------------------------------------------------------------------------------


def test_parameter_defaults_come_from_main_parameters(tmp_path: Path, hooklib: ModuleType) -> None:
    """Covers: NFR-08, DEP-01 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    assert defaults["LLM_MODE"] == "online"
    assert defaults["ENTRA_MODE"] == "create"
    assert defaults["AZURE_PRINCIPAL_TYPE"] == "User"
    assert defaults["EXISTING_API_CLIENT_ID"] == ""
    assert "AZURE_ENV_NAME" not in defaults
    assert hooklib.setting("LLM_MODE", {"LLM_MODE": " offline "}, defaults) == "offline"
    assert hooklib.setting("LLM_MODE", {"LLM_MODE": "  "}, defaults) == "online"
    assert hooklib.setting("UNKNOWN", {}, defaults) == ""
    assert hooklib.missing_settings(["A", "B", "C"], {"A": "x", "B": " "}) == ["B", "C"]
    assert hooklib.is_guid(str(uuid.uuid4()))
    assert not hooklib.is_guid("my-subscription")
    custom = tmp_path / "main.parameters.json"
    custom.write_text(json.dumps({"parameters": {"a": {"value": "${X=1}-${Y}"}, "b": {"reference": {}}}}))
    assert hooklib.parameter_defaults(custom) == {"X": "1"}


def _catalog_entry(name: str, version: str, sku: str, usage: str) -> dict[str, Any]:
    return {"model": {"name": name, "version": version, "skus": [{"name": sku, "usageName": usage}]}}


def test_model_checks_report_missing_models_and_quota(hooklib: ModuleType) -> None:
    """Covers: NFR-08 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    requests = hooklib.model_requests({}, defaults)
    assert [r.deployment for r in requests] == ["reasoning (tower)", "small (tower)", "small (enclave)"]
    assert requests[1].name == requests[2].name == defaults["SMALL_MODEL_NAME"]
    assert [r.capacity for r in requests] == [
        int(defaults["REASONING_MODEL_CAPACITY"]),
        int(defaults["SMALL_MODEL_CAPACITY"]),
        int(defaults["ENCLAVE_MODEL_CAPACITY"]),
    ]
    with pytest.raises(hooklib.HookError, match="SMALL_MODEL_CAPACITY"):
        hooklib.model_requests({"SMALL_MODEL_CAPACITY": "lots"}, defaults)

    sku = defaults["MODEL_SKU_NAME"]
    reasoning, small = requests[0], requests[1]
    catalog = [
        _catalog_entry(reasoning.name, reasoning.version, sku, "OpenAI.GlobalStandard.reasoning"),
        _catalog_entry(small.name, small.version, sku, "OpenAI.GlobalStandard.small"),
        _catalog_entry("gpt-4.1", "2025-04-14", "Standard", "OpenAI.Standard.gpt-4.1"),
    ]
    small_total = small.capacity + requests[2].capacity
    usages = [
        {"name": {"value": "OpenAI.GlobalStandard.reasoning"}, "limit": 1000, "currentValue": 0},
        {"name": {"value": "openai.globalstandard.small"}, "limit": small_total, "currentValue": 1},
    ]
    errors, warnings = hooklib.check_models(requests, catalog, usages)
    assert errors == []
    assert len(warnings) == 1
    assert f"{small_total}K TPM requested by small (tower), small (enclave)" in warnings[0]

    errors, warnings = hooklib.check_models(requests, catalog[1:], usages[1:])
    assert errors == [f"reasoning (tower): model {reasoning.name} {reasoning.version} ({sku}) is not available"]
    _, warnings = hooklib.check_models(requests[:1], catalog, [])
    assert warnings == [
        "no quota information for OpenAI.GlobalStandard.reasoning; check the quota in the Foundry portal"
    ]
    hint = hooklib.model_fix_hint(catalog, "swedencentral")
    assert "gpt-4.1 2025-04-14 (Standard)" in hint
    assert "azd env set SMALL_MODEL_NAME" in hint


def test_soft_deleted_matches_only_this_environment_and_region(hooklib: ModuleType) -> None:
    """Covers: NFR-05, DEP-04 (VAL-C07)."""
    sub = "/subscriptions/00000000-0000-0000-0000-000000000000"
    items = [
        {"name": "kv-tagged", "properties": {"location": "swedencentral", "tags": {"azd-env-name": "demo"}}},
        {
            "name": "kv-by-id",
            "properties": {
                "location": "Sweden Central",
                "vaultId": f"{sub}/resourceGroups/rg-demo-tower/providers/Microsoft.KeyVault/vaults/kv-1",
                "deletionDate": "2026-04-01T10:00:00Z",
                "scheduledPurgeDate": "2026-07-01T10:00:00Z",
            },
        },
        {"name": "ais-enclave", "location": "", "id": f"{sub}/resourceGroups/RG-DEMO-ENCLAVE/deletedAccounts/x"},
        {"name": "apim-other", "properties": {"serviceId": f"{sub}/resourceGroups/rg-demo2-tower/x"}},
        {"name": "kv-other-region", "properties": {"location": "eastus", "tags": {"azd-env-name": "demo"}}},
        {"name": "kv-other-env", "tags": {"azd-env-name": "demo-2"}},
    ]
    matches = hooklib.soft_deleted_matches(items, "demo", "swedencentral")
    assert [m["name"] for m in matches] == ["kv-tagged", "kv-by-id", "ais-enclave"]
    assert hooklib.describe_deleted("Key Vault", matches[1]) == (
        "soft-deleted Key Vault kv-by-id (deleted 2026-04-01, purge scheduled 2026-07-01)"
    )
    assert hooklib.describe_deleted("Key Vault", {}) == "soft-deleted Key Vault ? (deleted ?, purge scheduled ?)"


def test_existing_mode_checklist_and_deployer_roles(hooklib: ModuleType) -> None:
    """Covers: DEP-01, SEC-02 (VAL-C01)."""
    env = {
        "AZURE_TENANT_ID": "tenant-1",
        "UI_CLIENT_ID": "ui-app",
        "ID_UI_PRINCIPAL_ID": "id-ui-oid",
        "ORCHESTRATOR_PRINCIPAL_ID": "orch-oid",
        "RISK_PRINCIPAL_ID": "risk-oid",
        "SAFETY_PRINCIPAL_ID": "safety-oid",
        "NEGOTIATION_PRINCIPAL_ID": "neg-oid",
        "APIM_PRINCIPAL_ID": "apim-oid",
        "UI_URL": "https://ui.example/",
    }
    lines = hooklib.existing_mode_checklist(env)
    assert len(lines) == 6
    text = "\n".join(lines)
    assert "https://login.microsoftonline.com/tenant-1/v2.0, subject id-ui-oid" in text
    assert "orch-oid -> shipyard-enclave app role Impact.Read" in text
    assert "orch-oid, risk-oid, safety-oid, neg-oid -> shipyard-tools app role Tools.Read" in text
    assert "apim-oid -> shipyard-partners app role Partner.Invoke" in text
    assert "https://ui.example/ and http://localhost:8000/" in text
    assert "<APIM_PRINCIPAL_ID not set>" in "\n".join(hooklib.existing_mode_checklist({}))
    user_roles = hooklib.deployer_roles("User", "create")
    assert user_roles[-1] == "app roles Planner and SafetyOfficer on shipyard-ui and shipyard-api"
    assert len(hooklib.deployer_roles("ServicePrincipal", "create")) == len(user_roles) - 1
    assert len(hooklib.deployer_roles("User", "existing")) == len(user_roles) - 1


def test_graph_application_urls_are_safe(hooklib: ModuleType) -> None:
    """Covers: DEP-05 (VAL-C07)."""
    assert hooklib.unique_names(" shipyard-api-abc, ,shipyard-ui-abc,") == ["shipyard-api-abc", "shipyard-ui-abc"]
    assert hooklib.unique_names(None) == []
    assert hooklib.graph_application_url("shipyard-api-abc") == "/applications(uniqueName='shipyard-api-abc')"
    for name in ("x'),y", "a b", "../applications", ""):
        with pytest.raises(hooklib.HookError):
            hooklib.graph_application_url(name)


def test_run_step_logs_one_line_per_step(capsys: pytest.CaptureFixture[str], hooklib: ModuleType) -> None:
    """Covers: DEP-03 (VAL-C01)."""
    assert hooklib.run_step("cosmos seed", lambda: "120 documents")

    def hook_error() -> str:
        raise hooklib.HookError("run azd provision")

    def missing_package() -> str:
        raise ModuleNotFoundError("No module named 'mssql_python'", name="mssql_python")

    def unexpected() -> str:
        raise KeyError("COSMOS_ENDPOINT")

    assert not hooklib.run_step("a", hook_error)
    assert not hooklib.run_step("b", missing_package)
    assert not hooklib.run_step("c", unexpected)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "[hook] cosmos seed: 120 documents"
    assert lines[1] == "[hook] a: FAILED - run azd provision"
    assert lines[2].startswith("[hook] b: FAILED - Python package missing (mssql_python)")
    assert "infra/hooks/requirements.txt" in lines[2]
    assert lines[3] == "[hook] c: FAILED - KeyError: 'COSMOS_ENDPOINT'"
