"""Helpers shared by the azd hooks (Specification/08-infrastructure.md §10.2).

The hooks run with azd's Python executor: the working directory is the script's folder ``infra/hooks`` and the
packages of ``requirements.txt`` are installed into ``infra/hooks/hooks_env``. Everything here is either pure or
receives its I/O dependencies as arguments, so ``tests/infra`` exercises it offline. Azure SDKs and ``httpx`` are
imported lazily.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_SOURCE = REPO_ROOT / "src" / "data_seed"
PARAMETERS_FILE = REPO_ROOT / "infra" / "main.parameters.json"
ENCLAVE_DIR = REPO_ROOT / "data" / "enclave"
KNOWLEDGE_FILE = REPO_ROOT / "data" / "knowledge" / "knowledge-documents.json"

ARM_ENDPOINT = "https://management.azure.com"
ARM_SCOPE = "https://management.azure.com/.default"
GRAPH_ENDPOINT = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"

RESOURCE_PROVIDERS: tuple[str, ...] = (
    "Microsoft.App",
    "Microsoft.ApiManagement",
    "Microsoft.CognitiveServices",
    "Microsoft.ContainerRegistry",
    "Microsoft.DocumentDB",
    "Microsoft.Insights",
    "Microsoft.KeyVault",
    "Microsoft.ManagedIdentity",
    "Microsoft.Network",
    "Microsoft.OperationalInsights",
    "Microsoft.Search",
    "Microsoft.Sql",
    "Microsoft.Storage",
    "Microsoft.Web",
)

EXISTING_CLIENT_ID_SETTINGS: tuple[str, ...] = (
    "EXISTING_API_CLIENT_ID",
    "EXISTING_UI_CLIENT_ID",
    "EXISTING_ENCLAVE_CLIENT_ID",
    "EXISTING_TOOLS_CLIENT_ID",
    "EXISTING_PARTNERS_CLIENT_ID",
)
EXISTING_APP_ID_URI_SETTINGS: tuple[str, ...] = (
    "EXISTING_API_APP_ID_URI",
    "EXISTING_UI_APP_ID_URI",
    "EXISTING_ENCLAVE_APP_ID_URI",
    "EXISTING_TOOLS_APP_ID_URI",
    "EXISTING_PARTNERS_APP_ID_URI",
)
EXISTING_SETTINGS: tuple[str, ...] = EXISTING_CLIENT_ID_SETTINGS + EXISTING_APP_ID_URI_SETTINGS

SEARCH_INDEX_NAME = "shipyard-knowledge"
RETRY_TIMEOUT_SECONDS = 600.0


class HookError(RuntimeError):
    """A failure with an actionable message; the hook prints it and exits non-zero."""


class HttpStatusError(HookError):
    """An unexpected HTTP status of an ARM or Microsoft Graph call."""

    def __init__(self, method: str, url: str, status_code: int, detail: str) -> None:
        super().__init__(f"{method} {url} returned HTTP {status_code}: {detail}")
        self.status_code = status_code


# ---------------------------------------------------------------------------------------------------------------------
# Output, settings and environment
# ---------------------------------------------------------------------------------------------------------------------


def log(step: str, result: str) -> None:
    """Every hook step logs one line ``[hook] <step>: <result>`` (08 §10.2)."""
    print(f"[hook] {step}: {result}", flush=True)


def use_seed_code() -> None:
    """Make ``shipyard_seed`` (``src/data_seed``) importable; the hooks use its standard-library helpers only."""
    path = str(SEED_SOURCE)
    if path not in sys.path:
        sys.path.insert(0, path)


_PLACEHOLDER = re.compile(r"\$\{(?P<name>[A-Za-z0-9_]+)(?:=(?P<default>[^}]*))?\}")


def parameter_defaults(path: Path = PARAMETERS_FILE) -> dict[str, str]:
    """Defaults of the ``${NAME=default}`` bindings in ``main.parameters.json`` (single source of the defaults)."""
    document = json.loads(path.read_text(encoding="utf-8"))
    defaults: dict[str, str] = {}
    for entry in document.get("parameters", {}).values():
        value = entry.get("value") if isinstance(entry, dict) else None
        if isinstance(value, str):
            for match in _PLACEHOLDER.finditer(value):
                if match.group("default") is not None:
                    defaults[match.group("name")] = match.group("default")
    return defaults


def setting(name: str, env: Mapping[str, str] | None = None, defaults: Mapping[str, str] | None = None) -> str:
    """The azd environment value of ``name``, or the default of ``main.parameters.json`` when unset or empty."""
    environ = os.environ if env is None else env
    value = (environ.get(name) or "").strip()
    if value:
        return value
    return (parameter_defaults() if defaults is None else defaults).get(name, "")


def missing_settings(names: Iterable[str], env: Mapping[str, str]) -> list[str]:
    return [name for name in names if not (env.get(name) or "").strip()]


def is_guid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return True


def missing_packages_message(error: ImportError) -> str:
    return (
        f"Python package missing ({error.name or error}). azd installs infra/hooks/requirements.txt into "
        "infra/hooks/hooks_env; when a virtual environment is active, azd uses it instead. Deactivate it or run "
        "`pip install -r infra/hooks/requirements.txt` in it, then re-run the command (or `azd hooks run <hook>`)."
    )


# ---------------------------------------------------------------------------------------------------------------------
# Credentials, tokens and REST calls (ARM, Microsoft Graph)
# ---------------------------------------------------------------------------------------------------------------------


def azd_credential(tenant_id: str | None) -> Any:
    """``AzureDeveloperCliCredential`` of the ``azd auth login`` identity."""
    try:
        from azure.identity import AzureDeveloperCliCredential
    except ImportError as error:
        raise HookError(missing_packages_message(error)) from error
    return AzureDeveloperCliCredential(tenant_id=tenant_id or "", process_timeout=60)


def token_claims(token: str) -> dict[str, Any]:
    """Unverified JWT payload (only used to report the signed-in principal)."""
    try:
        payload = token.split(".")[1]
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(decoded)
    except (IndexError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


_AUTHORIZATION_URI = re.compile(r'authorization_uri="https://[^/"]+/(?P<tenant>[^/"]+)"', re.IGNORECASE)


def tenant_from_challenge(header: str | None) -> str | None:
    """Tenant ID from the ``WWW-Authenticate`` challenge of an unauthenticated ARM subscription request."""
    match = _AUTHORIZATION_URI.search(header or "")
    return match.group("tenant") if match else None


def discover_tenant_id(subscription_id: str, timeout: float = 30.0) -> str | None:
    """Tenant of the subscription, without credentials (AZURE_TENANT_ID is an output of the first provision)."""
    try:
        import httpx
    except ImportError:
        return None

    try:
        response = httpx.get(
            f"{ARM_ENDPOINT}/subscriptions/{subscription_id}", params={"api-version": "2022-12-01"}, timeout=timeout
        )
    except httpx.HTTPError:
        return None
    return tenant_from_challenge(response.headers.get("WWW-Authenticate"))


def retry_after_seconds(value: str | None, attempt: int) -> float:
    try:
        return max(1.0, min(float(value or ""), 60.0))
    except ValueError:
        return float(min(5 * 2**attempt, 60))


def error_detail(response: Any) -> str:
    """``code: message`` of an ARM / Graph error body, else the start of the body."""
    try:
        body = response.json()
    except ValueError:
        return (response.text or "").strip()[:300]
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return f"{error.get('code', '')}: {error.get('message', '')}".strip(": ")
    return json.dumps(body)[:300]


class RestClient:
    """Minimal bearer-token REST client for ARM or Microsoft Graph (retries 429, 5xx and network errors)."""

    _TRANSIENT = frozenset({429, 500, 502, 503, 504})
    _ATTEMPTS = 4

    def __init__(
        self,
        credential: Any,
        endpoint: str = ARM_ENDPOINT,
        scope: str = ARM_SCOPE,
        *,
        transport: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        try:
            import httpx
        except ImportError as error:
            raise HookError(missing_packages_message(error)) from error
        self._credential = credential
        self._scope = scope
        self._token: Any = None
        self._sleep = sleep
        self._transport_error = httpx.TransportError
        self._http = httpx.Client(base_url=endpoint, timeout=60.0, transport=transport)

    def access_token(self) -> str:
        if self._token is None or self._token.expires_on - 300 < time.time():
            try:
                self._token = self._credential.get_token(self._scope)
            except Exception as error:
                raise HookError(
                    f"cannot get a token for {self._scope} from azd ({error}). Run `azd auth login` and retry."
                ) from error
        return self._token.token

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Any = None,
        expected: Iterable[int] = (200, 201, 202, 204),
    ) -> Any:
        expected_codes = set(expected)
        last = self._ATTEMPTS - 1
        for attempt in range(self._ATTEMPTS):
            headers = {"Authorization": f"Bearer {self.access_token()}"}
            try:
                response = self._http.request(method, url, params=params, json=body, headers=headers)
            except self._transport_error as error:
                if attempt == last:
                    raise HookError(f"{method} {url} failed: {error!r}. Check the network connection.") from error
                self._sleep(retry_after_seconds(None, attempt))
                continue
            if response.status_code in self._TRANSIENT and attempt < last:
                self._sleep(retry_after_seconds(response.headers.get("Retry-After"), attempt))
                continue
            break
        if response.status_code not in expected_codes:
            raise HttpStatusError(method, str(response.request.url), response.status_code, error_detail(response))
        return response

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> dict[str, Any]:
        response = self.request("GET", url, params=params, expected=(200,))
        return response.json()

    def list_all(self, url: str, params: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        """Follow ``nextLink`` / ``@odata.nextLink`` pages and return all ``value`` items."""
        items: list[dict[str, Any]] = []
        page: dict[str, Any] = self.get_json(url, params)
        while True:
            items.extend(page.get("value") or [])
            next_link = page.get("nextLink") or page.get("@odata.nextLink")
            if not next_link:
                return items
            page = self.get_json(next_link)

    def wait_for_operation(self, response: Any, timeout: float = 300.0) -> None:
        """Poll an ARM asynchronous operation (``Azure-AsyncOperation`` or ``Location``) until it finishes."""
        if response.status_code not in (201, 202):
            return
        operation = response.headers.get("Azure-AsyncOperation")
        location = response.headers.get("Location")
        if not operation and not location:
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._sleep(retry_after_seconds(response.headers.get("Retry-After"), 0))
            if operation:
                response = self.request("GET", operation, expected=(200,))
                status = str(response.json().get("status", ""))
                if status.lower() in ("succeeded", "failed", "canceled", "cancelled"):
                    if status.lower() != "succeeded":
                        raise HookError(f"ARM operation {operation} ended with status {status}")
                    return
            else:
                response = self.request("GET", location, expected=(200, 202, 204))
                if response.status_code != 202:
                    return
        raise HookError(f"ARM operation did not finish within {timeout:.0f}s")

    def close(self) -> None:
        self._http.close()


# ---------------------------------------------------------------------------------------------------------------------
# Retry while data-plane role assignments propagate
# ---------------------------------------------------------------------------------------------------------------------


def status_code_of(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def is_retryable(error: BaseException) -> bool:
    """HTTP 403: a data-plane role assignment is not effective yet."""
    return status_code_of(error) == 403


def short_error(error: BaseException, limit: int = 160) -> str:
    text = " ".join(str(error).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def run_step(name: str, action: Callable[[], str]) -> bool:
    """Run one hook step and log ``[hook] <name>: <result>``; a failure is logged as ``FAILED`` and returns False."""
    try:
        result = action()
    except HookError as error:
        log(name, f"FAILED - {error}")
        return False
    except ImportError as error:
        log(name, f"FAILED - {missing_packages_message(error)}")
        return False
    except Exception as error:
        log(name, f"FAILED - {type(error).__name__}: {short_error(error, 800)}")
        return False
    log(name, result)
    return True


def retry[T](
    step: str,
    action: Callable[[], T],
    *,
    retryable: Callable[[BaseException], bool] = is_retryable,
    timeout: float = RETRY_TIMEOUT_SECONDS,
    first_delay: float = 10.0,
    max_delay: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> T:
    """Run ``action``; retry retryable failures with exponential backoff until ``timeout`` seconds have passed."""
    deadline = clock() + timeout
    delay = first_delay
    while True:
        try:
            return action()
        except Exception as error:
            remaining = deadline - clock()
            if not retryable(error) or remaining <= 0:
                raise
            wait = min(delay, max_delay, remaining)
            log(step, f"not ready yet ({short_error(error)}); retrying in {wait:.0f}s")
            sleep(wait)
            delay = min(delay * 2, max_delay)


# ---------------------------------------------------------------------------------------------------------------------
# Enclave documents (read by the postdeploy hook) and AI Search
# ---------------------------------------------------------------------------------------------------------------------

_CONTENT_TYPES = {".json": "application/json", ".md": "text/markdown; charset=utf-8", ".txt": "text/plain"}


@dataclass(frozen=True)
class BlobTarget:
    path: Path
    container: str
    blob: str

    @property
    def content_type(self) -> str:
        return _CONTENT_TYPES.get(self.path.suffix.lower(), "application/octet-stream")


def enclave_blob_targets(root: Path = ENCLAVE_DIR) -> list[BlobTarget]:
    """``data/enclave/<container>/<blob>``; ``work-type-map.json`` goes to ``reference/work-type-map.json`` (05 §5)."""
    targets: list[BlobTarget] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root).as_posix()
        if any(part.startswith(".") for part in relative.split("/")):
            continue
        if relative == "work-type-map.json":
            targets.append(BlobTarget(path, "reference", "work-type-map.json"))
            continue
        container, _, blob = relative.partition("/")
        if not blob:
            raise HookError(f"data/enclave/{relative}: put the file in a folder named after its blob container")
        targets.append(BlobTarget(path, container, blob))
    return targets


KNOWLEDGE_FIELDS: tuple[str, ...] = (
    "id",
    "docType",
    "refId",
    "title",
    "content",
    "contractId",
    "subcontractorId",
    "topic",
)


def _field(
    name: str, *, key: bool = False, searchable: bool = False, filterable: bool = False, facetable: bool = False
):
    return {
        "name": name,
        "type": "Edm.String",
        "key": key,
        "searchable": searchable,
        "filterable": filterable,
        "facetable": facetable,
        "sortable": False,
        "retrievable": True,
    }


def knowledge_index_definition(name: str = SEARCH_INDEX_NAME) -> dict[str, Any]:
    """Index of 05 §4 in REST shape (accepted by ``SearchIndexClient.create_or_update_index``)."""
    return {
        "name": name,
        "fields": [
            _field("id", key=True, filterable=True),
            _field("docType", filterable=True, facetable=True),
            _field("refId", filterable=True),
            _field("title", searchable=True),
            _field("content", searchable=True),
            _field("contractId", filterable=True),
            _field("subcontractorId", filterable=True),
            _field("topic", filterable=True),
        ],
        "semantic": {
            "defaultConfiguration": "default",
            "configurations": [
                {
                    "name": "default",
                    "prioritizedFields": {
                        "titleField": {"fieldName": "title"},
                        "prioritizedContentFields": [{"fieldName": "content"}],
                    },
                }
            ],
        },
    }


def knowledge_documents(path: Path = KNOWLEDGE_FILE) -> list[dict[str, Any]]:
    """The knowledge documents projected onto the index fields."""
    documents = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(documents, list):
        raise HookError(f"{path} must contain a JSON array")
    projected = []
    for document in documents:
        if not isinstance(document, dict) or not document.get("id"):
            raise HookError(f"{path}: every document needs an 'id'")
        projected.append({field: document.get(field) for field in KNOWLEDGE_FIELDS})
    return projected


# ---------------------------------------------------------------------------------------------------------------------
# preprovision checks
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelRequest:
    deployment: str
    name: str
    version: str
    sku: str
    capacity: int


def model_requests(env: Mapping[str, str], defaults: Mapping[str, str] | None = None) -> list[ModelRequest]:
    """The three model deployments of main.bicep (tower reasoning and small, enclave small)."""
    defaults = parameter_defaults() if defaults is None else defaults

    def value(name: str) -> str:
        return setting(name, env, defaults)

    def capacity(name: str) -> int:
        try:
            return int(value(name))
        except ValueError as error:
            raise HookError(f"{name} must be an integer (thousands of tokens per minute)") from error

    sku = value("MODEL_SKU_NAME")
    small = (value("SMALL_MODEL_NAME"), value("SMALL_MODEL_VERSION"))
    return [
        ModelRequest(
            "reasoning (tower)",
            value("REASONING_MODEL_NAME"),
            value("REASONING_MODEL_VERSION"),
            sku,
            capacity("REASONING_MODEL_CAPACITY"),
        ),
        ModelRequest("small (tower)", *small, sku, capacity("SMALL_MODEL_CAPACITY")),
        ModelRequest("small (enclave)", *small, sku, capacity("ENCLAVE_MODEL_CAPACITY")),
    ]


def _model_skus(entry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return list((entry.get("model") or {}).get("skus") or [])


def find_model(catalog: Iterable[Mapping[str, Any]], name: str, version: str, sku: str) -> Mapping[str, Any] | None:
    """The SKU entry of ``name``/``version`` with deployment SKU ``sku`` in the regional model catalog."""
    for entry in catalog:
        model = entry.get("model") or {}
        if model.get("name") != name or model.get("version") != version:
            continue
        for candidate in _model_skus(entry):
            if str(candidate.get("name", "")).lower() == sku.lower():
                return candidate
    return None


def available_gpt_models(catalog: Iterable[Mapping[str, Any]]) -> list[str]:
    """``name version (SKUs)`` of every GPT model of the region, for the error message."""
    found: dict[tuple[str, str], set[str]] = {}
    for entry in catalog:
        model = entry.get("model") or {}
        name = str(model.get("name", ""))
        if name.startswith("gpt-"):
            skus = found.setdefault((name, str(model.get("version", ""))), set())
            skus.update(str(s.get("name")) for s in _model_skus(entry) if s.get("name"))
    return [
        f"{name} {version} ({', '.join(sorted(skus)) or 'no SKU'})" for (name, version), skus in sorted(found.items())
    ]


def check_models(
    requests: Iterable[ModelRequest], catalog: list[Mapping[str, Any]], usages: Iterable[Mapping[str, Any]]
) -> tuple[list[str], list[str]]:
    """Return ``(errors, warnings)``: missing models are errors, insufficient quota is a warning (NFR-08)."""
    errors: list[str] = []
    warnings: list[str] = []
    needed: dict[str, int] = {}
    labels: dict[str, list[str]] = {}
    for request in requests:
        sku_entry = find_model(catalog, request.name, request.version, request.sku)
        if sku_entry is None:
            errors.append(
                f"{request.deployment}: model {request.name} {request.version} ({request.sku}) is not available"
            )
            continue
        usage_name = str(sku_entry.get("usageName") or f"OpenAI.{request.sku}.{request.name}")
        needed[usage_name] = needed.get(usage_name, 0) + request.capacity
        labels.setdefault(usage_name, []).append(request.deployment)
    by_name = {str((u.get("name") or {}).get("value", "")).lower(): u for u in usages}
    for usage_name, capacity in needed.items():
        usage = by_name.get(usage_name.lower())
        if usage is None:
            warnings.append(f"no quota information for {usage_name}; check the quota in the Foundry portal")
            continue
        free = float(usage.get("limit", 0)) - float(usage.get("currentValue", 0))
        if free < capacity:
            warnings.append(
                f"{usage_name}: {free:g}K TPM free, {capacity}K TPM requested by {', '.join(labels[usage_name])} "
                "(lower the *_CAPACITY settings or request more quota; existing deployments of this environment "
                "are counted as used)"
            )
    return errors, warnings


def model_fix_hint(catalog: list[Mapping[str, Any]], location: str) -> str:
    models = available_gpt_models(catalog)
    listing = "; ".join(models) if models else "none"
    return (
        f"GPT models in {location}: {listing}. Choose available models with `azd env set SMALL_MODEL_NAME <name>`, "
        "`azd env set SMALL_MODEL_VERSION <version>` (and REASONING_MODEL_NAME / REASONING_MODEL_VERSION, "
        "MODEL_SKU_NAME), or pick another AZURE_LOCATION."
    )


def normalize_location(value: str) -> str:
    return re.sub(r"\s+", "", value or "").lower()


def _resource_group_pattern(environment_name: str) -> re.Pattern[str]:
    return re.compile(rf"/resourcegroups/rg-{re.escape(environment_name.lower())}-(tower|enclave|partners)(/|$)")


def soft_deleted_matches(
    items: Iterable[Mapping[str, Any]], environment_name: str, location: str
) -> list[Mapping[str, Any]]:
    """Soft-deleted resources of this environment in this region (tag ``azd-env-name`` or resource group name)."""
    pattern = _resource_group_pattern(environment_name)
    region = normalize_location(location)
    matches = []
    for item in items:
        properties = item.get("properties") or {}
        tags = item.get("tags") or properties.get("tags") or {}
        item_location = normalize_location(str(item.get("location") or properties.get("location") or ""))
        ids = [str(item.get("id", "")), str(properties.get("vaultId", "")), str(properties.get("serviceId", ""))]
        same_env = tags.get("azd-env-name") == environment_name or any(pattern.search(i.lower()) for i in ids)
        if same_env and (not item_location or item_location == region):
            matches.append(item)
    return matches


def describe_deleted(kind: str, item: Mapping[str, Any]) -> str:
    properties = item.get("properties") or {}
    deleted = str(properties.get("deletionDate") or properties.get("deletionTime") or "?")[:10]
    purge = str(properties.get("scheduledPurgeDate") or "?")[:10]
    return f"soft-deleted {kind} {item.get('name', '?')} (deleted {deleted}, purge scheduled {purge})"


# ---------------------------------------------------------------------------------------------------------------------
# postprovision / postdown texts
# ---------------------------------------------------------------------------------------------------------------------


def existing_mode_checklist(env: Mapping[str, str]) -> list[str]:
    """The administrator checklist of 08 §6 with the concrete IDs of this environment."""

    def value(name: str) -> str:
        return env.get(name) or f"<{name} not set>"

    tenant = value("AZURE_TENANT_ID")
    ui_url = (env.get("UI_URL") or "<UI_URL not set>").rstrip("/")
    return [
        f"1. shipyard-ui ({value('UI_CLIENT_ID')}): federated credential issuer "
        f"https://login.microsoftonline.com/{tenant}/v2.0, subject {value('ID_UI_PRINCIPAL_ID')}, "
        "audience api://AzureADTokenExchange",
        f"2. G01: service principal {value('ORCHESTRATOR_PRINCIPAL_ID')} -> shipyard-enclave app role Impact.Read",
        "2. G02: service principals "
        + ", ".join(
            value(name)
            for name in (
                "ORCHESTRATOR_PRINCIPAL_ID",
                "RISK_PRINCIPAL_ID",
                "SAFETY_PRINCIPAL_ID",
                "NEGOTIATION_PRINCIPAL_ID",
            )
        )
        + " -> shipyard-tools app role Tools.Read",
        f"2. G03: service principal {value('APIM_PRINCIPAL_ID')} -> shipyard-partners app role Partner.Invoke",
        "3. G04: presenters -> app roles Planner and SafetyOfficer on shipyard-ui and shipyard-api",
        f"4. shipyard-ui SPA redirect URIs: {ui_url}/ and http://localhost:8000/",
    ]


def deployer_roles(principal_type: str, entra_mode: str) -> list[str]:
    """Roles of the deployer granted by main.bicep (08 §4). The deployer has no data-plane role on Cosmos DB, SQL or
    the enclave storage: they have no public endpoint, and the seeding jobs use their own identities (08 §3.11)."""
    roles = [
        "AcrPush on the container registry",
        "Search Index Data Contributor and Search Service Contributor on the search service",
        "Cognitive Services OpenAI User and Azure AI User on the tower Foundry resource",
    ]
    if principal_type == "User" and entra_mode == "create":
        roles.append("app roles Planner and SafetyOfficer on shipyard-ui and shipyard-api")
    return roles


def unique_names(value: str | None) -> list[str]:
    return [name.strip() for name in (value or "").split(",") if name.strip()]


def graph_application_url(unique_name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", unique_name):
        raise HookError(f"unexpected application uniqueName {unique_name!r}")
    return f"/applications(uniqueName='{unique_name}')"
