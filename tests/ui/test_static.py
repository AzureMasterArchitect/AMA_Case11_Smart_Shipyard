"""Static single-page app, public configuration and generic error handling of the BFF (06 sections 1.3 and 4)."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from shipyard_common.config import get_settings
from shipyard_common.contracts import ErrorResponse
from shipyard_ui import app as app_module
from shipyard_ui.app import STATIC_DIR, create_app

from tests.ui.support import TENANT_ID, UI_APP_ID_URI, UI_CLIENT_ID

JS_DIR = STATIC_DIR / "js"


def test_index_is_served_at_the_root_with_security_headers(dev_client: TestClient) -> None:
    """Covers: FR-14, SEC-07 (VAL-I01)."""
    response = dev_client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<script type="module" src="/js/main.js"></script>' in response.text
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "'unsafe-inline'" not in csp
    assert "connect-src 'self' https://login.microsoftonline.com" in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-cache"
    assert "strict-transport-security" not in response.headers


def test_hsts_is_sent_behind_https(dev_client: TestClient) -> None:
    """Covers: SEC-08 (VAL-C01)."""
    response = dev_client.get("https://testserver/healthz")

    assert response.headers["strict-transport-security"] == "max-age=31536000"


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/js/main.js", "text/javascript"),
        ("/styles.css", "text/css"),
        ("/favicon.svg", "image/svg+xml"),
    ],
)
def test_spa_assets_are_served(dev_client: TestClient, path: str, content_type: str) -> None:
    """Covers: FR-14 (VAL-I01)."""
    response = dev_client.get(path)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)
    assert response.headers["cache-control"] == "no-cache"


def test_every_module_imported_by_the_spa_exists() -> None:
    """Covers: FR-14, NFR-09 (VAL-I01)."""
    imports = set()
    for script in JS_DIR.glob("*.js"):
        imports |= {(script.name, name) for name in re.findall(r"from\s+['\"]\./([\w.-]+)['\"]", script.read_text())}

    assert imports
    missing = [f"{source} imports ./{name}" for source, name in sorted(imports) if not (JS_DIR / name).is_file()]
    assert missing == []


def test_spa_renders_text_without_html_injection_sinks() -> None:
    """Covers: SEC-06, SEC-07 (VAL-U10)."""
    offenders = [
        f"{script.name}: {sink}"
        for script in sorted(JS_DIR.glob("*.js"))
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function")
        if sink in script.read_text()
    ]

    assert offenders == []


def test_health_endpoint(dev_client: TestClient) -> None:
    """Covers: NFR-04 (VAL-C04)."""
    response = dev_client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_config_in_dev_mode_tells_the_spa_to_skip_msal(dev_client: TestClient) -> None:
    """Covers: NFR-07, CON-01 (VAL-I01)."""
    response = dev_client.get("/api/config")

    assert response.status_code == 200
    body = response.json()
    assert body["authMode"] == "dev"
    assert body["hullId"] == "H-2601"
    assert [co["id"] for co in body["changeOrders"]] == ["CO-117", "CO-118", "CO-119"]
    assert all(co["title"].isascii() and co["title"] for co in body["changeOrders"])
    assert response.headers["cache-control"] == "no-store"


def test_config_in_entra_mode_holds_the_public_msal_settings_only(entra_client: TestClient) -> None:
    """Covers: SEC-01, SEC-02 (VAL-C01)."""
    response = entra_client.get("/api/config")

    assert response.status_code == 200
    body = response.json()
    assert body["authMode"] == "entra"
    assert body["tenantId"] == TENANT_ID
    assert body["clientId"] == UI_CLIENT_ID
    assert body["authority"] == f"https://login.microsoftonline.com/{TENANT_ID}"
    assert body["apiScope"] == f"{UI_APP_ID_URI}/user_impersonation"
    assert set(body) == {"tenantId", "clientId", "authority", "apiScope", "authMode", "hullId", "changeOrders"}


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/api/unknown", 404, "NOT_FOUND"),
        ("GET", "/no-such-page.html", 404, "NOT_FOUND"),
        ("DELETE", "/api/runs", 405, "INVALID_REQUEST"),
        ("POST", "/", 405, "INVALID_REQUEST"),
    ],
)
def test_unknown_routes_and_methods_return_error_responses(
    dev_client: TestClient, method: str, path: str, status: int, code: str
) -> None:
    """Covers: NFR-09 (VAL-I01)."""
    response = dev_client.request(method, path)

    assert response.status_code == status
    body = ErrorResponse.model_validate(response.json())
    assert body.error == code


def test_api_documentation_endpoints_are_disabled(dev_client: TestClient) -> None:
    """Covers: SEC-08 (VAL-C01)."""
    assert dev_client.get("/docs").status_code == 404
    assert dev_client.get("/openapi.json").status_code == 404


def test_unexpected_errors_return_internal_without_details(make_client, backend) -> None:
    """Covers: NFR-03, SEC-08 (VAL-C01)."""

    def explode(request):
        raise RuntimeError("secret stack detail")

    backend.orchestrator.on("GET", "/yard", explode)
    client = make_client("dev")

    response = client.get("/api/yard")

    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "INTERNAL"
    assert "secret" not in response.text


def test_app_reads_its_settings_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: NFR-07 (VAL-I01)."""
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("DATA_BACKEND", "local")
    monkeypatch.setenv("ORCHESTRATOR_URL", "http://127.0.0.1:8088")
    monkeypatch.setenv("COMMIT_API_URL", "http://127.0.0.1:8085")
    get_settings.cache_clear()

    with TestClient(create_app()) as client:
        assert client.get("/api/config").json()["authMode"] == "dev"
        assert client.get("/api/me").json()["name"] == "Local Developer (dev auth)"


def test_module_level_app_is_importable_without_configuration() -> None:
    """Covers: NFR-04, NFR-07 (VAL-C04)."""
    client = TestClient(app_module.app)  # no lifespan: the shared module-level clients stay open

    assert client.get("/healthz").json() == {"status": "ok"}
