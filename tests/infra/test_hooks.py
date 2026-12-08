"""Tests of the azd hooks with fakes: preprovision, postprovision and postdown (offline, no Azure).

ARM and Microsoft Graph calls go through the real ``hooklib.RestClient`` with ``httpx.MockTransport``; the Azure AI
Search and Blob Storage SDK clients run unchanged on a fake ``requests`` adapter, so the tests also check how the hooks
use the pinned SDK versions on the wire.
"""

from __future__ import annotations

import ast
import functools
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from tests.infra.support import HOOKS_DIR, INFRA_DIR, REPO_ROOT, FakeCredential, Sent, sdk_transport

SUBSCRIPTION = "00000000-0000-0000-0000-0000000000aa"
ENV_NAME = "demo"
LOCATION = "swedencentral"
BASE_ENV = {"AZURE_ENV_NAME": ENV_NAME, "AZURE_LOCATION": LOCATION, "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION}

Responder = Callable[[httpx.Request, re.Match[str]], httpx.Response]


def reply(status: int = 200, body: Any = None, headers: dict[str, str] | None = None) -> Responder:
    return lambda request, match: httpx.Response(status, json=body, headers=headers)


def no_sleep(seconds: float) -> None:
    raise AssertionError(f"unexpected sleep of {seconds}s")


class FakeAzure:
    """ARM / Microsoft Graph routes for ``hooklib.RestClient`` (``httpx.MockTransport``); unknown routes are 404."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, re.Pattern[str], Responder]] = []
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    def on(self, method: str, path: str, responder: Responder) -> None:
        self.routes.append((method, re.compile(path), responder))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for method, pattern, responder in self.routes:
            match = pattern.fullmatch(request.url.path)
            if method == request.method and match:
                return responder(request, match)
        error = {"code": "NotFound", "message": f"no fake for {request.method} {request.url.path}"}
        return httpx.Response(404, json={"error": error})

    def client(self, hooklib: ModuleType, credential: Any = None, *, graph: bool = False) -> Any:
        endpoint, scope = (
            (hooklib.GRAPH_ENDPOINT, hooklib.GRAPH_SCOPE) if graph else (hooklib.ARM_ENDPOINT, hooklib.ARM_SCOPE)
        )
        return hooklib.RestClient(
            credential or FakeCredential(),
            endpoint,
            scope,
            transport=httpx.MockTransport(self.handle),
            sleep=self.sleeps.append,
        )

    def paths(self, method: str) -> list[str]:
        return [request.url.path for request in self.requests if request.method == method]


# ---------------------------------------------------------------------------------------------------------------------
# preprovision
# ---------------------------------------------------------------------------------------------------------------------


def test_preprovision_checks_python_and_the_environment(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: CON-02, DEP-01, NFR-08 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    assert preprovision.check_python((3, 12, 4)) == "Python 3.12.4"
    assert preprovision.check_python((3, 13, 0)) == "Python 3.13.0"
    with pytest.raises(hooklib.HookError, match="3.12 or later"):
        preprovision.check_python((3, 11, 9))
    assert preprovision.check_environment(BASE_ENV, defaults) == (
        f"environment demo, location swedencentral, subscription {SUBSCRIPTION}, ENTRA_MODE=create, LLM_MODE=online"
    )
    assert "LLM_MODE=offline" in preprovision.check_environment({**BASE_ENV, "LLM_MODE": "offline"}, defaults)
    invalid = [
        ({"AZURE_LOCATION": " "}, "AZURE_LOCATION"),
        ({"AZURE_ENV_NAME": "x" * 21}, "at most 20"),
        ({"AZURE_SUBSCRIPTION_ID": "my-subscription"}, "GUID"),
        ({"ENTRA_MODE": "import"}, "ENTRA_MODE='import'"),
        ({"LLM_MODE": "mock"}, "LLM_MODE='mock'"),
        ({"AZURE_PRINCIPAL_TYPE": "Group"}, "User or ServicePrincipal"),
    ]
    for override, message in invalid:
        with pytest.raises(hooklib.HookError, match=message):
            preprovision.check_environment({**BASE_ENV, **override}, defaults)


def test_preprovision_existing_mode_needs_all_application_values(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-01, SEC-03 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    assert set(hooklib.EXISTING_SETTINGS) <= set(defaults), "every EXISTING_* value is a main.parameters.json binding"
    assert "created by main.bicep" in preprovision.check_existing_mode(BASE_ENV, defaults)
    existing = {**BASE_ENV, "ENTRA_MODE": "existing"}
    with pytest.raises(hooklib.HookError) as error:
        preprovision.check_existing_mode(existing, defaults)
    assert all(name in str(error.value) for name in hooklib.EXISTING_SETTINGS)
    values = {
        name: f"0000000{i}-0000-0000-0000-000000000000" for i, name in enumerate(hooklib.EXISTING_CLIENT_ID_SETTINGS)
    }
    values |= {name: f"api://shipyard-{i}" for i, name in enumerate(hooklib.EXISTING_APP_ID_URI_SETTINGS)}
    assert len(values) == 10
    assert "all ten" in preprovision.check_existing_mode({**existing, **values}, defaults)
    first = hooklib.EXISTING_CLIENT_ID_SETTINGS[0]
    with pytest.raises(hooklib.HookError, match=first):
        preprovision.check_existing_mode({**existing, **values, first: "shipyard-api"}, defaults)


def test_preprovision_resolves_the_deployer_from_the_azd_sign_in(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-01, DEP-03 (VAL-C01)."""
    oid, tid = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    user = FakeAzure().client(hooklib, FakeCredential({"oid": oid, "tid": tid}))
    assert preprovision.resolve_principal(BASE_ENV, user) == f"{oid} (User, from azd sign-in) in tenant {tid}"
    explicit = "33333333-3333-3333-3333-333333333333"
    resolved = preprovision.resolve_principal({**BASE_ENV, "AZURE_PRINCIPAL_ID": explicit}, user)
    assert resolved.startswith(f"{explicit} (User, from AZURE_PRINCIPAL_ID)")
    app = FakeAzure().client(hooklib, FakeCredential({"oid": oid, "tid": tid, "idtyp": "app"}))
    assert "(ServicePrincipal, from azd sign-in)" in preprovision.resolve_principal(BASE_ENV, app)
    anonymous = FakeAzure().client(hooklib, FakeCredential({"tid": tid}))
    with pytest.raises(hooklib.HookError, match="AZURE_PRINCIPAL_ID"):
        preprovision.resolve_principal(BASE_ENV, anonymous)


def _bicep_resource_namespaces() -> set[str]:
    namespaces = set()
    for path in INFRA_DIR.rglob("*.bicep"):
        namespaces.update(re.findall(r"'(Microsoft\.[A-Za-z]+)/[^'@]+@", path.read_text(encoding="utf-8")))
    return namespaces - {"Microsoft.Authorization", "Microsoft.Graph", "Microsoft.Resources"}


def test_preprovision_registers_the_resource_providers(preprovision: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-01, DEP-04 (VAL-C01, VAL-C06)."""
    assert set(hooklib.RESOURCE_PROVIDERS) == _bicep_resource_namespaces()
    states = {
        "Microsoft.App": ["Registered"],
        "Microsoft.Sql": ["NotRegistered", "Registering", "Registered"],
        "Microsoft.Search": ["Registering", "Registered"],
    }

    def provider(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        queue = states[match["namespace"]]
        state = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(200, json={"namespace": match["namespace"], "registrationState": state})

    fake = FakeAzure()
    fake.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/(?P<namespace>[\w.]+)", provider)
    fake.on("POST", rf"/subscriptions/{SUBSCRIPTION}/providers/(?P<namespace>[\w.]+)/register", reply(200, {}))
    now, sleeps = [0.0], []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    result = preprovision.register_providers(
        fake.client(hooklib), SUBSCRIPTION, namespaces=tuple(states), sleep=sleep, clock=lambda: now[0]
    )
    assert result == "3 registered (newly registered: Microsoft.Sql, Microsoft.Search)"
    assert fake.paths("POST") == [f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.Sql/register"]
    assert sleeps == [10.0, 10.0]
    assert {request.url.params["api-version"] for request in fake.requests} == {"2021-04-01"}

    stuck = FakeAzure()
    stuck.on(
        "GET", rf"/subscriptions/{SUBSCRIPTION}/providers/[\w.]+", reply(200, {"registrationState": "Registering"})
    )
    now[0] = 0.0
    with pytest.raises(hooklib.HookError, match="still registering after 600s: Microsoft.App"):
        preprovision.register_providers(
            stuck.client(hooklib), SUBSCRIPTION, namespaces=("Microsoft.App",), sleep=sleep, clock=lambda: now[0]
        )
    assert stuck.paths("POST") == []


def _model_routes(fake: FakeAzure, catalog: list[dict[str, Any]], usages: list[dict[str, Any]]) -> None:
    base = rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.CognitiveServices/locations/{LOCATION}"

    def models(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        if request.url.params.get("$skipToken"):
            return httpx.Response(200, json={"value": catalog[1:]})
        next_link = str(request.url.copy_add_param("$skipToken", "page-2"))
        return httpx.Response(200, json={"value": catalog[:1], "nextLink": next_link})

    fake.on("GET", base + "/models", models)
    fake.on("GET", base + "/usages", reply(200, {"value": usages}))


def _catalog(requests: list[Any]) -> list[dict[str, Any]]:
    entries = {
        (r.name, r.version): {
            "kind": "OpenAI",
            "model": {
                "name": r.name,
                "version": r.version,
                "skus": [{"name": r.sku, "usageName": f"OpenAI.{r.sku}.{r.name}"}],
            },
        }
        for r in requests
    }
    return [*entries.values(), {"model": {"name": "gpt-4.1", "version": "2025-04-14", "skus": [{"name": "Standard"}]}}]


def _usages(requests: list[Any], limit: int) -> list[dict[str, Any]]:
    names = {f"OpenAI.{r.sku}.{r.name}" for r in requests}
    return [{"name": {"value": name}, "limit": limit, "currentValue": 0} for name in sorted(names)]


def test_preprovision_checks_models_and_quota_in_the_region(
    capsys: pytest.CaptureFixture[str], preprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: NFR-08 (VAL-C01)."""
    requests = hooklib.model_requests({}, hooklib.parameter_defaults())
    fake = FakeAzure()
    _model_routes(fake, _catalog(requests), _usages(requests, limit=1000))
    result = preprovision.check_model_availability(fake.client(hooklib), SUBSCRIPTION, LOCATION, requests)
    assert result.startswith(f"{requests[0].sku} in {LOCATION}: reasoning (tower) {requests[0].name}")
    assert result.endswith("; quota sufficient")
    assert {request.url.params["api-version"] for request in fake.requests} == {"2024-10-01"}
    assert len(fake.paths("GET")) == 3, "models (two pages) and usages"

    low = FakeAzure()
    _model_routes(low, _catalog(requests), _usages(requests, limit=5))
    result = preprovision.check_model_availability(low.client(hooklib), SUBSCRIPTION, LOCATION, requests)
    assert result.endswith("; 2 quota warning(s)")
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[hook] model quota: WARNING")]
    assert len(warnings) == 2

    missing = hooklib.model_requests({"SMALL_MODEL_NAME": "gpt-unknown"}, hooklib.parameter_defaults())
    with pytest.raises(hooklib.HookError) as error:
        preprovision.check_model_availability(fake.client(hooklib), SUBSCRIPTION, LOCATION, missing)
    message = str(error.value)
    assert f"small (tower): model gpt-unknown {missing[1].version} ({missing[1].sku}) is not available" in message
    assert f"GPT models in {LOCATION}: gpt-4.1 2025-04-14 (Standard)" in message


def _deleted_vault(name: str, resource_group: str, location: str = LOCATION) -> dict[str, Any]:
    vault_id = (
        f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{resource_group}/providers/Microsoft.KeyVault/vaults/{name}"
    )
    return {
        "id": f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.KeyVault/locations/{location}/deletedVaults/{name}",
        "name": name,
        "properties": {
            "vaultId": vault_id,
            "location": location,
            "deletionDate": "2026-04-01T08:00:00Z",
            "scheduledPurgeDate": "2026-06-30T08:00:00Z",
        },
    }


def test_preprovision_warns_about_soft_deleted_resources(
    capsys: pytest.CaptureFixture[str], preprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: NFR-05, DEP-04 (VAL-C07, VAL-C06)."""
    fake = FakeAzure()
    vaults = [_deleted_vault("kv-demo", "rg-demo-tower"), _deleted_vault("kv-other", "rg-other-tower")]
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.KeyVault/deletedVaults",
        reply(200, {"value": vaults}),
    )
    denied = {"error": {"code": "AuthorizationFailed", "message": "no access"}}
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.CognitiveServices/deletedAccounts",
        reply(403, denied),
    )
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.ApiManagement/deletedservices",
        reply(200, {"value": []}),
    )
    result = preprovision.warn_soft_deleted(fake.client(hooklib), SUBSCRIPTION, ENV_NAME, LOCATION)
    assert result.startswith("1 found. Provisioning fails with a name conflict until they are purged")
    out = capsys.readouterr().out
    assert "[hook] soft-deleted resources: WARNING cannot list deleted Foundry (Cognitive Services) accounts" in out
    assert (
        "[hook] soft-deleted resources: WARNING soft-deleted Key Vault kv-demo (deleted 2026-04-01, purge scheduled "
        f"2026-06-30), id {vaults[0]['id']}"
    ) in out
    assert "kv-other" not in out

    empty = FakeAzure()
    for path in ("Microsoft.KeyVault/deletedVaults", "Microsoft.CognitiveServices/deletedAccounts"):
        empty.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/{path}", reply(200, {"value": []}))
    empty.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.ApiManagement/deletedservices", reply(200, {}))
    assert preprovision.warn_soft_deleted(empty.client(hooklib), SUBSCRIPTION, ENV_NAME, LOCATION) == (
        "none for this environment"
    )


def _ready_subscription(hooklib: ModuleType) -> FakeAzure:
    fake = FakeAzure()
    requests = hooklib.model_requests({}, hooklib.parameter_defaults())
    fake.on("GET", rf"/subscriptions/{SUBSCRIPTION}/providers/[\w.]+", reply(200, {"registrationState": "Registered"}))
    _model_routes(fake, _catalog(requests), _usages(requests, limit=1000))
    fake.on(
        "GET",
        rf"/subscriptions/{SUBSCRIPTION}/providers/[\w.]+/(deletedVaults|deletedAccounts|deletedservices)",
        reply(200, {"value": []}),
    )
    return fake


def test_preprovision_run_checks_locally_before_calling_azure(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, preprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DEP-01, DEP-03, NFR-08 (VAL-C01)."""
    fake = _ready_subscription(hooklib)
    assert preprovision.run(BASE_ENV, arm=fake.client(hooklib))
    out = capsys.readouterr().out
    for step in ("python", "environment", "entra mode", "deployer", "resource providers", "models"):
        assert re.search(rf"^\[hook\] {step}: (?!FAILED)", out, re.MULTILINE), step
    assert "[hook] soft-deleted resources: none for this environment" in out
    assert "[hook] resource providers: 14 registered" in out

    untouched = _ready_subscription(hooklib)
    assert not preprovision.run({**BASE_ENV, "AZURE_ENV_NAME": "x" * 21}, arm=untouched.client(hooklib))
    assert not preprovision.run({**BASE_ENV, "SMALL_MODEL_CAPACITY": "many"}, arm=untouched.client(hooklib))
    assert untouched.requests == [], "local checks fail before any Azure call"
    out = capsys.readouterr().out
    assert "[hook] environment: FAILED - the environment name" in out
    assert "[hook] models: FAILED - SMALL_MODEL_CAPACITY must be an integer" in out

    monkeypatch.setattr(preprovision, "run", lambda env: True)
    assert preprovision.main() == 0
    monkeypatch.setattr(preprovision, "run", lambda env: False)
    assert preprovision.main() == 1
    assert "[hook] preprovision: FAILED - fix the issue above" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------------------------
# postprovision: AI Search (Cosmos DB, SQL and enclave storage are seeded by the jobs, tests/data_seed)
# ---------------------------------------------------------------------------------------------------------------------


def _search_service(failed: frozenset[str] = frozenset()) -> Callable[[Sent], tuple[int, Any]]:
    def handler(request: Sent) -> tuple[int, Any]:
        if request.method == "PUT" and request.path == "/indexes('shipyard-knowledge')":
            return 201, {**request.json(), "@odata.etag": '"0x8DD0000000000001"'}
        if request.method == "POST" and request.path == "/indexes('shipyard-knowledge')/docs/search.index":
            results = [
                {
                    "key": action["id"],
                    "status": action["id"] not in failed,
                    "errorMessage": "Document is invalid" if action["id"] in failed else None,
                    "statusCode": 400 if action["id"] in failed else 201,
                }
                for action in request.json()["value"]
            ]
            return (207 if failed else 200), {"value": results}
        return 404, {"error": {"code": "ResourceNotFound", "message": request.path}}

    return handler


def _patch_search_clients(monkeypatch: pytest.MonkeyPatch, transport: Any) -> None:
    documents_module = pytest.importorskip("azure.search.documents")
    indexes_module = pytest.importorskip("azure.search.documents.indexes")
    monkeypatch.setattr(
        indexes_module, "SearchIndexClient", functools.partial(indexes_module.SearchIndexClient, transport=transport)
    )
    monkeypatch.setattr(
        documents_module, "SearchClient", functools.partial(documents_module.SearchClient, transport=transport)
    )


def test_load_knowledge_index_creates_the_index_and_merges_the_documents(
    monkeypatch: pytest.MonkeyPatch, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, DEP-04 (VAL-C01, VAL-C06)."""
    transport, sent = sdk_transport(_search_service())
    _patch_search_clients(monkeypatch, transport)
    credential = FakeCredential()
    env = {"SEARCH_ENDPOINT": "https://srch-demo.search.windows.net"}
    result = postprovision.load_knowledge_index(env, credential)
    assert result == "index shipyard-knowledge (semantic configuration default): 23 documents merged or uploaded"
    index_request, documents_request = sent
    assert index_request.method == "PUT"
    assert index_request.json() == hooklib.knowledge_index_definition()
    assert index_request.headers["Prefer"] == "return=representation"
    actions = documents_request.json()["value"]
    assert {action.pop("@search.action") for action in actions} == {"mergeOrUpload"}
    assert actions == hooklib.knowledge_documents()
    assert all(request.headers["Authorization"].startswith("Bearer ") for request in sent)
    assert set(credential.scopes) == {("https://search.azure.com/.default",)}


def test_load_knowledge_index_fails_when_documents_are_rejected(
    monkeypatch: pytest.MonkeyPatch, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01 (VAL-C01)."""
    rejected = hooklib.knowledge_documents()[0]["id"]
    transport, _ = sdk_transport(_search_service(frozenset({rejected})))
    _patch_search_clients(monkeypatch, transport)
    with pytest.raises(hooklib.HookError, match=f"1 knowledge documents were not indexed: {rejected}"):
        postprovision.load_knowledge_index(
            {"SEARCH_ENDPOINT": "https://srch-demo.search.windows.net"}, FakeCredential()
        )


# ---------------------------------------------------------------------------------------------------------------------
# postprovision: run, checklist and summary
# ---------------------------------------------------------------------------------------------------------------------


def test_postprovision_run_reports_a_failed_step(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, DEP-01, DEP-04 (VAL-C01, VAL-C06)."""
    env = {name: "value" for name in postprovision.REQUIRED_OUTPUTS} | {"UI_URL": "https://ui.example/"}
    called: list[str] = []

    def step(name: str, error: str | None = None) -> Callable[[Any, Any], str]:
        def action(env: Any, credential: Any) -> str:
            called.append(name)
            if error:
                raise hooklib.HookError(error)
            return f"{name} done"

        return action

    assert not hasattr(postprovision, "seed_cosmos"), "Cosmos DB has no public endpoint; the tower job seeds it"
    monkeypatch.setattr(postprovision, "load_knowledge_index", step("search", "index rejected"))
    assert not postprovision.run(env, credential=FakeCredential())
    assert called == ["search"]
    out = capsys.readouterr().out.splitlines()
    assert "[hook] search index: FAILED - index rejected" in out
    assert any(line.startswith("[hook] entra checklist: ENTRA_MODE=create;") for line in out)
    assert "[hook] summary: UI_URL https://ui.example/ (LLM_MODE=online)" in out
    assert any(
        line.startswith("[hook] summary: next: `azd up` deploys the services now and the data-seed") for line in out
    )
    assert any(line.startswith("[hook] summary: FAILED steps: search index.") for line in out)

    monkeypatch.setattr(postprovision, "load_knowledge_index", step("search"))
    assert postprovision.run(env, credential=FakeCredential())
    assert "FAILED" not in capsys.readouterr().out

    assert not postprovision.run({"AZURE_SUBSCRIPTION_ID": SUBSCRIPTION}, credential=FakeCredential())
    out = capsys.readouterr().out
    assert "[hook] postprovision: FAILED - missing azd environment values AZURE_TENANT_ID, SEARCH_ENDPOINT;" in out


def test_postprovision_checklist_and_summary(
    capsys: pytest.CaptureFixture[str], postprovision: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DEP-01, SEC-02 (VAL-C01)."""
    defaults = hooklib.parameter_defaults()
    assert postprovision.entra_checklist({}, defaults).startswith("ENTRA_MODE=create;")
    assert capsys.readouterr().out == ""
    message = postprovision.entra_checklist({"ENTRA_MODE": "existing", "APIM_PRINCIPAL_ID": "apim-oid"}, defaults)
    assert "an administrator must complete the steps above" in message
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 6 and all(line.startswith("[hook] entra checklist: ") for line in lines)
    assert any("apim-oid -> shipyard-partners app role Partner.Invoke" in line for line in lines)
    summary = postprovision.summary_lines({"UI_URL": "https://ui.example"}, defaults, ["sql ledger"])
    assert summary[0] == "UI_URL https://ui.example (LLM_MODE=online)"
    assert summary[3].startswith("deployer roles: AcrPush on the container registry;")
    assert summary[3].endswith("app roles Planner and SafetyOfficer on shipyard-ui and shipyard-api")
    assert summary[-1].startswith("FAILED steps: sql ledger.") and "azd hooks run postprovision" in summary[-1]
    service_principal = postprovision.summary_lines({"AZURE_PRINCIPAL_TYPE": "ServicePrincipal"}, defaults, [])
    assert "Planner" not in service_principal[3] and len(service_principal) == 4


# ---------------------------------------------------------------------------------------------------------------------
# postdeploy (data-seed service): the seeding jobs
# ---------------------------------------------------------------------------------------------------------------------

DEPLOY_ENV = {
    "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
    "AZURE_TENANT_ID": "tenant-1",
    "AZURE_TOWER_RESOURCE_GROUP": "rg-demo-tower",
    "AZURE_ENCLAVE_RESOURCE_GROUP": "rg-demo-enclave",
    "SEED_TOWER_JOB_NAME": "caj-seed-tower-abc",
    "SEED_ENCLAVE_JOB_NAME": "caj-seed-enclave-abc",
}
TOWER_JOB = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-demo-tower/providers/Microsoft.App/jobs/caj-seed-tower-abc"
)
ENCLAVE_JOB = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-demo-enclave/providers/Microsoft.App/jobs/caj-seed-enclave-abc"
)
SEED_IMAGE = "crabc.azurecr.io/smart-shipyard-case11/data-seed-demo:azd-deploy-1793290000"
ENCLAVE_JOB_ENV = [
    {"name": "AZURE_CLIENT_ID", "value": "seed-enclave-client"},
    {"name": "SEED_TARGET", "value": "enclave"},
    {"name": "ENCLAVE_BLOB_ENDPOINT", "value": "https://stencabc.blob.core.windows.net/"},
]
START_OPERATION = "/subscriptions/x/providers/Microsoft.App/locations/swedencentral/containerappOperationResults/op-1"


def _job(name: str, image: str, env: list[dict[str, str]]) -> dict[str, Any]:
    container = {"name": "main", "image": image, "resources": {"cpu": 0.5, "memory": "1Gi"}, "env": env}
    return {"name": name, "properties": {"template": {"containers": [container]}}}


def _seed_jobs(
    statuses: dict[str, list[str]], tower_image: str = SEED_IMAGE, enclave_start_status: int = 200
) -> FakeAzure:
    """The two jobs: the tower start is asynchronous (202 + Location), the enclave start answers at once."""
    fake = FakeAzure()
    polls = {label: iter(sequence) for label, sequence in statuses.items()}
    last: dict[str, str] = {}

    def execution(label: str) -> Responder:
        def respond(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
            last[label] = next(polls[label], last.get(label, "Running"))
            return httpx.Response(200, json={"name": match["name"], "properties": {"status": last[label]}})

        return respond

    fake.on("GET", TOWER_JOB, reply(200, _job("caj-seed-tower-abc", tower_image, [])))
    fake.on(
        "GET",
        ENCLAVE_JOB,
        reply(200, _job("caj-seed-enclave-abc", "mcr.microsoft.com/k8se/quickstart-jobs:latest", ENCLAVE_JOB_ENV)),
    )
    location = f"https://management.azure.com{START_OPERATION}"
    fake.on("POST", f"{TOWER_JOB}/start", reply(202, None, {"Location": location, "Retry-After": "1"}))
    fake.on("GET", START_OPERATION, reply(200, {"name": "caj-seed-tower-abc-x1"}))
    enclave_start = {"name": "caj-seed-enclave-abc-y1"}
    if enclave_start_status >= 300:
        enclave_start = {"error": {"code": "ContainerAppJobStartFailed", "message": "quota exceeded"}}
    fake.on("POST", f"{ENCLAVE_JOB}/start", reply(enclave_start_status, enclave_start))
    fake.on("GET", rf"{TOWER_JOB}/executions/(?P<name>[\w-]+)", execution("tower"))
    fake.on("GET", rf"{ENCLAVE_JOB}/executions/(?P<name>[\w-]+)", execution("enclave"))
    return fake


def test_postdeploy_starts_both_seeding_jobs_and_waits_for_them(
    capsys: pytest.CaptureFixture[str], postdeploy: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, SEC-10, SEC-05, DEP-01, DEP-04 (VAL-C01, VAL-C06)."""
    fake = _seed_jobs({"tower": ["Running", "Succeeded"], "enclave": ["Succeeded"]})
    sleeps: list[float] = []

    assert postdeploy.run(DEPLOY_ENV, arm=fake.client(hooklib), sleep=sleeps.append, clock=lambda: 0.0)

    assert fake.paths("POST") == [f"{TOWER_JOB}/start", f"{ENCLAVE_JOB}/start"]
    tower_start, enclave_start = (request for request in fake.requests if request.method == "POST")
    assert tower_start.content == b"", "the tower job runs its own template (seed data is in the image)"
    template = json.loads(enclave_start.content)
    [container] = template["containers"]
    assert container["image"] == SEED_IMAGE, "the enclave job runs the deployed data-seed image"
    assert container["name"] == "main" and container["resources"] == {"cpu": 0.5, "memory": "1Gi"}
    env = {entry["name"]: entry["value"] for entry in container["env"]}
    assert {name: env[name] for name in ("AZURE_CLIENT_ID", "SEED_TARGET", "ENCLAVE_BLOB_ENDPOINT")} == {
        entry["name"]: entry["value"] for entry in ENCLAVE_JOB_ENV
    }
    hooklib.use_seed_code()
    from shipyard_seed import documents

    sent = {
        (d.container, d.blob): (d.content_type, d.data)
        for d in documents.decode_documents(env[documents.ENVIRONMENT_VARIABLE])
    }
    expected = {
        (target.container, target.blob): (target.content_type, target.path.read_bytes())
        for target in hooklib.enclave_blob_targets()
    }
    assert sent == expected and len(sent) == 8
    assert {request.url.params["api-version"] for request in fake.requests if "/jobs/" in request.url.path} == {
        "2025-01-01"
    }
    assert sleeps == [1.0, postdeploy.POLL_SECONDS]
    out = capsys.readouterr().out.splitlines()
    assert f"[hook] seed image: {SEED_IMAGE}" in out
    assert (
        "[hook] seed tower: execution caj-seed-tower-abc-x1 started (Cosmos DB baseline, SQL ledger schema and user)"
        in out
    )
    assert "[hook] seed enclave: execution caj-seed-enclave-abc-y1 started (data/enclave documents)" in out
    assert "[hook] seed enclave: execution caj-seed-enclave-abc-y1 Succeeded" in out
    assert "[hook] seed tower: execution caj-seed-tower-abc-x1 Succeeded" in out
    assert out[-1] == "[hook] summary: Cosmos DB, SQL ledger and enclave storage seeded by the seeding jobs"
    assert all(SEED_IMAGE not in line or "seed image" in line for line in out)
    assert not any(documents.ENVIRONMENT_VARIABLE in line for line in out), "the documents are never logged"


def test_postdeploy_fails_on_the_placeholder_image_and_on_failed_executions(
    capsys: pytest.CaptureFixture[str], postdeploy: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DATA-01, SEC-10, DEP-04 (VAL-C01, VAL-C06)."""
    placeholder = _seed_jobs({}, tower_image=postdeploy.PLACEHOLDER_JOB_IMAGE)
    assert not postdeploy.run(DEPLOY_ENV, arm=placeholder.client(hooklib), sleep=no_sleep, clock=lambda: 0.0)
    assert placeholder.paths("POST") == []
    out = capsys.readouterr().out
    assert "still runs the placeholder image; deploy the seed image first with `azd deploy data-seed`" in out

    failed = _seed_jobs({"tower": ["Failed"], "enclave": ["Succeeded"]})
    sleeps: list[float] = []
    assert not postdeploy.run(DEPLOY_ENV, arm=failed.client(hooklib), sleep=sleeps.append, clock=lambda: 0.0)
    assert sleeps == [1.0], "both executions are terminal at the first poll"
    out = capsys.readouterr().out.splitlines()
    assert (
        "[hook] seed tower: FAILED - execution caj-seed-tower-abc-x1 ended Failed; see Azure portal > rg-demo-tower > "
        "caj-seed-tower-abc > Execution history > the execution's console logs"
    ) in out
    assert out[-1].startswith("[hook] summary: FAILED seeding: tower.")
    assert "azd hooks run postdeploy --service data-seed" in out[-1]

    rejected = _seed_jobs({"tower": ["Succeeded"]}, enclave_start_status=409)
    assert not postdeploy.run(DEPLOY_ENV, arm=rejected.client(hooklib), sleep=sleeps.append, clock=lambda: 0.0)
    out = capsys.readouterr().out.splitlines()
    assert any(line.startswith("[hook] seed enclave: FAILED - POST") and "quota exceeded" in line for line in out)
    assert "[hook] seed tower: execution caj-seed-tower-abc-x1 Succeeded" in out, "the tower execution is still awaited"
    assert out[-1].startswith("[hook] summary: FAILED seeding: enclave.")

    elapsed = [0.0]

    def wait(seconds: float) -> None:
        elapsed[0] += seconds

    slow = _seed_jobs({"tower": ["Running"], "enclave": ["Running"]})
    assert not postdeploy.run(DEPLOY_ENV, arm=slow.client(hooklib), sleep=wait, clock=lambda: elapsed[0])
    assert postdeploy.WAIT_TIMEOUT_SECONDS <= elapsed[0] < postdeploy.WAIT_TIMEOUT_SECONDS + 2 * postdeploy.POLL_SECONDS
    out = capsys.readouterr().out
    assert "FAILED - execution caj-seed-tower-abc-x1 is still Running after the wait" in out
    assert "FAILED - execution caj-seed-enclave-abc-y1 is still Running after the wait" in out

    untouched = FakeAzure()
    assert not postdeploy.run({"AZURE_SUBSCRIPTION_ID": SUBSCRIPTION}, arm=untouched.client(hooklib))
    assert untouched.requests == []
    assert "[hook] postdeploy: FAILED - missing azd environment values AZURE_TENANT_ID," in capsys.readouterr().out


def test_postdeploy_enclave_template_replaces_only_the_documents(postdeploy: ModuleType, hooklib: ModuleType) -> None:
    """Covers: SEC-05, SEC-10, DEP-04 (VAL-C06)."""
    stale = [*ENCLAVE_JOB_ENV, {"name": "SEED_ENCLAVE_DOCUMENTS", "value": "stale"}]
    job = _job("caj-seed-enclave-abc", "mcr.microsoft.com/k8se/quickstart-jobs:latest", stale)
    template = postdeploy.enclave_template(job, SEED_IMAGE, "fresh")
    assert template == {
        "containers": [
            {
                "name": "main",
                "resources": {"cpu": 0.5, "memory": "1Gi"},
                "image": SEED_IMAGE,
                "env": [*ENCLAVE_JOB_ENV, {"name": "SEED_ENCLAVE_DOCUMENTS", "value": "fresh"}],
            }
        ]
    }
    assert job["properties"]["template"]["containers"][0]["env"] == stale, "the job definition is not modified"
    with pytest.raises(hooklib.HookError, match="has no container"):
        postdeploy.enclave_template({"name": "empty", "properties": {}}, SEED_IMAGE, "fresh")
    with pytest.raises(hooklib.HookError, match="placeholder image"):
        postdeploy.deployed_image(_job("caj", "", []))


# ---------------------------------------------------------------------------------------------------------------------
# postdown
# ---------------------------------------------------------------------------------------------------------------------

GRAPH_APPLICATION = r"/v1\.0/applications\(uniqueName='(?P<name>[\w.-]+)'\)"


def _directory(applications: dict[str, str], purge_after: int = 0) -> tuple[FakeAzure, list[str], dict[str, int]]:
    """Microsoft Graph: applications by uniqueName; ``deletedItems`` answers 404 ``purge_after`` times first."""
    fake = FakeAzure()
    deleted: list[str] = []
    purges: dict[str, int] = {}

    def get(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        object_id = applications.get(match["name"])
        if object_id is None:
            return httpx.Response(404, json={"error": {"code": "Request_ResourceNotFound", "message": "not found"}})
        return httpx.Response(200, json={"id": object_id})

    def delete(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        deleted.append(match["id"])
        return httpx.Response(204)

    def purge(request: httpx.Request, match: re.Match[str]) -> httpx.Response:
        purges[match["id"]] = purges.get(match["id"], 0) + 1
        return httpx.Response(204 if purges[match["id"]] > purge_after else 404)

    fake.on("GET", GRAPH_APPLICATION, get)
    fake.on("DELETE", r"/v1\.0/applications/(?P<id>[\w-]+)", delete)
    fake.on("DELETE", r"/v1\.0/directory/deletedItems/(?P<id>[\w-]+)", purge)
    return fake, deleted, purges


def test_postdown_deletes_applications_permanently(postdown: ModuleType, hooklib: ModuleType) -> None:
    """Covers: DEP-05, NFR-05 (VAL-C07)."""
    fake, deleted, purges = _directory({"shipyard-api-abc": "obj-api"}, purge_after=2)
    credential = FakeCredential()
    graph = fake.client(hooklib, credential, graph=True)
    sleeps: list[float] = []
    assert (
        postdown.delete_application(graph, "shipyard-api-abc", sleeps.append)
        == "application obj-api deleted permanently"
    )
    assert deleted == ["obj-api"] and purges == {"obj-api": 3} and sleeps == [5.0, 5.0]
    assert str(fake.requests[0].url).startswith(
        "https://graph.microsoft.com/v1.0/applications(uniqueName='shipyard-api-abc')"
    )
    assert fake.requests[0].url.params["$select"] == "id"
    assert credential.scopes == [("https://graph.microsoft.com/.default",)]
    assert postdown.delete_application(graph, "shipyard-ui-abc", no_sleep) == "not found (already deleted)"

    slow, _, purges = _directory({"shipyard-ui-abc": "obj-ui"}, purge_after=99)
    sleeps.clear()
    assert postdown.delete_application(slow.client(hooklib, graph=True), "shipyard-ui-abc", sleeps.append) == (
        "application obj-ui deleted; not yet in deleted items (Entra purges it after 30 days)"
    )
    assert purges == {"obj-ui": 6} and sleeps == [5.0] * 5


def test_postdown_never_fails_azd_down(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, postdown: ModuleType, hooklib: ModuleType
) -> None:
    """Covers: DEP-05 (VAL-C07)."""
    names = "shipyard-api-abc, shipyard-ui-abc"
    untouched = FakeAzure()
    assert postdown.run(
        {"ENTRA_MODE": "existing", "ENTRA_APP_UNIQUE_NAMES": names}, graph=untouched.client(hooklib, graph=True)
    )
    assert postdown.run({"ENTRA_APP_UNIQUE_NAMES": " "}, graph=untouched.client(hooklib, graph=True))
    assert untouched.requests == [], "ENTRA_MODE=existing applications are never touched"

    fake, deleted, _ = _directory({"shipyard-api-abc": "obj-api", "shipyard-ui-abc": "obj-ui"})
    assert postdown.run({"ENTRA_APP_UNIQUE_NAMES": names}, graph=fake.client(hooklib, graph=True), sleep=no_sleep)
    assert deleted == ["obj-api", "obj-ui"]
    assert "[hook] entra apps: 2 applications removed" in capsys.readouterr().out

    forbidden = FakeAzure()
    denied = {"error": {"code": "Authorization_RequestDenied", "message": "Insufficient privileges"}}
    forbidden.on("GET", GRAPH_APPLICATION, reply(403, denied))
    assert not postdown.run(
        {"ENTRA_APP_UNIQUE_NAMES": names}, graph=forbidden.client(hooklib, graph=True), sleep=no_sleep
    )
    out = capsys.readouterr().out
    assert "returned HTTP 403: Authorization_RequestDenied: Insufficient privileges" in out
    assert (
        "[hook] entra apps: WARNING not deleted: shipyard-api-abc, shipyard-ui-abc. Delete the applications manually"
        in out
    )

    def explode(env: Any) -> bool:
        raise RuntimeError("token expired")

    monkeypatch.setattr(postdown, "run", explode)
    assert postdown.main() == 0
    assert "[hook] entra apps: FAILED - RuntimeError: token expired." in capsys.readouterr().out
    monkeypatch.setattr(postdown, "run", lambda env: False)
    assert postdown.main() == 0


# ---------------------------------------------------------------------------------------------------------------------
# Hook dependencies
# ---------------------------------------------------------------------------------------------------------------------

REQUIRED_PINS = {
    "azure-identity": "1.27.0",
    "azure-search-documents": "12.0.0",
    "httpx": "0.28.1",
}
DISTRIBUTIONS = {
    "azure.identity": "azure-identity",
    "azure.search.documents": "azure-search-documents",
    "httpx": "httpx",
}
# First-party packages that hooks may import from the repository (path of the package folder).
FIRST_PARTY = {
    "shipyard_common": REPO_ROOT / "src" / "shared" / "shipyard_common",
    "shipyard_seed": REPO_ROOT / "src" / "data_seed" / "shipyard_seed",
}


def _hook_requirements() -> dict[str, str]:
    pins = {}
    for line in (HOOKS_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
        requirement = line.split("#", 1)[0].strip()
        if requirement:
            match = re.fullmatch(r"(?P<name>[A-Za-z0-9_.-]+)(\[[\w,]+\])?==(?P<version>[0-9][\w.]*)", requirement)
            assert match, f"not pinned with ==: {requirement}"
            pins[match["name"].lower()] = match["version"]
    return pins


def _imports(path: Path, package: str | None = None) -> set[str]:
    modules = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = (
                f"{package}.{node.module}" if node.level and node.module else (package if node.level else node.module)
            )
            modules.add(module)
            if module in FIRST_PARTY:
                modules.update(f"{module}.{alias.name}" for alias in node.names)
    return modules


def test_hook_requirements_are_pinned_and_cover_every_import() -> None:
    """Covers: CON-05, DEP-03, NFR-09 (VAL-S02)."""
    pins = _hook_requirements()
    assert pins == REQUIRED_PINS
    pending = [(path, None) for path in sorted(HOOKS_DIR.glob("*.py"))]
    seen: set[Path] = set()
    third_party: set[str] = set()
    while pending:
        path, package = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for module in _imports(path, package):
            top = module.split(".")[0]
            if top in FIRST_PARTY:
                source = FIRST_PARTY[top] / (module.split(".")[1] + ".py") if "." in module else None
                if source and source.exists():
                    pending.append((source, top))
            elif top not in sys.stdlib_module_names and top not in {"hooklib", "__future__"}:
                third_party.add(module)
    seed_package = FIRST_PARTY["shipyard_seed"]
    assert seed_package / "documents.py" in seen, (
        "postdeploy encodes the enclave documents with shipyard_seed.documents"
    )
    assert seed_package / "job.py" not in seen, "the job's Azure SDK code runs in the job image, not in a hook"
    assert not any(FIRST_PARTY["shipyard_common"] in path.parents for path in seen), "no hook seeds data itself"
    for module in sorted(third_party):
        distribution = next(
            (d for prefix, d in DISTRIBUTIONS.items() if module == prefix or module.startswith(prefix + ".")), None
        )
        assert distribution in pins, f"{module} is imported by a hook but not pinned in infra/hooks/requirements.txt"
