"""On-behalf-of token exchange with MSAL Python (Specification/06-interfaces.md section 4.2)."""

from __future__ import annotations

import threading
from typing import Any

import msal
import pytest
from shipyard_common.auth import Principal
from shipyard_ui.errors import ApiError
from shipyard_ui.obo import COMMIT_SCOPE, PERMIT_SCOPE, MsalOboProvider, NoTokenProvider
from shipyard_ui.security import Caller

from tests.ui.support import API_APP_ID_URI, ID_UI_CLIENT_ID, PLANNER_NAME, PLANNER_OID, TENANT_ID, entra_settings

USER_TOKEN = "incoming-user-token"


class FakeMsalApp:
    """The parts of ``msal.ConfidentialClientApplication`` that the provider uses."""

    def __init__(
        self,
        result: dict[str, Any] | None = None,
        *,
        error: Exception | None = None,
        accounts: list[dict[str, Any]] | None = None,
        silent: dict[str, Any] | None = None,
    ) -> None:
        self.result = result if result is not None else {"access_token": "commit-api-token", "expires_in": 3600}
        self.error = error
        self.accounts = accounts or []
        self.silent = silent
        self.obo_calls: list[tuple[str, list[str]]] = []
        self.silent_calls: list[tuple[list[str], dict[str, Any]]] = []
        self.threads: list[int] = []

    def get_accounts(self) -> list[dict[str, Any]]:
        return self.accounts

    def acquire_token_silent(self, scopes: list[str], account: dict[str, Any]) -> dict[str, Any] | None:
        self.silent_calls.append((scopes, account))
        return self.silent

    def acquire_token_on_behalf_of(self, user_assertion: str, scopes: list[str]) -> dict[str, Any]:
        self.threads.append(threading.get_ident())
        self.obo_calls.append((user_assertion, scopes))
        if self.error is not None:
            raise self.error
        return self.result


class FakeCredential:
    def __init__(self) -> None:
        self.scopes: list[str] = []

    def get_token(self, *scopes: str) -> Any:
        self.scopes.extend(scopes)
        return type("AccessToken", (), {"token": "managed-identity-assertion"})()


def caller(token: str | None = USER_TOKEN, oid: str = PLANNER_OID) -> Caller:
    principal = Principal(
        object_id=oid,
        name=PLANNER_NAME,
        tenant_id=TENANT_ID,
        client_id="spa",
        delegated=True,
        scopes=frozenset({"user_impersonation"}),
        roles=frozenset({"Planner"}),
    )
    return Caller(principal=principal, token=token)


def provider(app: FakeMsalApp, **settings: Any) -> MsalOboProvider:
    return MsalOboProvider(entra_settings(**settings), app_factory=lambda: app)


async def test_user_token_is_exchanged_for_the_commit_api_scope_in_a_worker_thread() -> None:
    """Covers: FR-12, SEC-03 (VAL-U09)."""
    app = FakeMsalApp()

    token = await provider(app).token_for(caller(), COMMIT_SCOPE)

    assert token == "commit-api-token"
    assert app.obo_calls == [(USER_TOKEN, [f"{API_APP_ID_URI}/Schedule.Commit"])]
    assert app.threads[0] != threading.get_ident()  # MSAL blocks: never on the event loop thread


async def test_permit_issue_scope_is_requested_for_permits() -> None:
    """Covers: FR-17, SEC-04 (VAL-U09)."""
    app = FakeMsalApp()

    await provider(app, api_app_id_uri=API_APP_ID_URI + "/").token_for(caller(), PERMIT_SCOPE)

    assert app.obo_calls == [(USER_TOKEN, [f"{API_APP_ID_URI}/Permit.Issue"])]


async def test_a_cached_token_of_the_same_user_is_used_before_calling_entra() -> None:
    """Covers: FR-12, NFR-01 (VAL-C03)."""
    account = {"home_account_id": f"{PLANNER_OID}.{TENANT_ID}", "local_account_id": PLANNER_OID}
    app = FakeMsalApp(accounts=[account], silent={"access_token": "cached-token"})

    token = await provider(app).token_for(caller(), COMMIT_SCOPE)

    assert token == "cached-token"
    assert app.silent_calls == [([f"{API_APP_ID_URI}/Schedule.Commit"], account)]
    assert app.obo_calls == []


async def test_cached_tokens_of_other_users_are_never_used() -> None:
    """Covers: SEC-03 (VAL-U09)."""
    other = {"home_account_id": f"00000000-0000-0000-0000-000000000099.{TENANT_ID}", "local_account_id": "x"}
    app = FakeMsalApp(accounts=[other], silent={"access_token": "someone-elses-token"})

    token = await provider(app).token_for(caller(), COMMIT_SCOPE)

    assert token == "commit-api-token"
    assert app.silent_calls == []
    assert len(app.obo_calls) == 1


async def test_a_cache_miss_falls_back_to_the_obo_exchange() -> None:
    """Covers: FR-12 (VAL-C03)."""
    account = {"home_account_id": f"{PLANNER_OID}.{TENANT_ID}", "local_account_id": PLANNER_OID}
    app = FakeMsalApp(accounts=[account], silent=None)

    assert await provider(app).token_for(caller(), COMMIT_SCOPE) == "commit-api-token"
    assert len(app.silent_calls) == 1
    assert len(app.obo_calls) == 1


@pytest.mark.parametrize(
    ("result", "status", "code", "entra_code"),
    [
        (
            {
                "error": "invalid_grant",
                "error_description": "AADSTS65001: The user or administrator has not consented to use the "
                "application.\r\nTrace ID: 1\r\nCorrelation ID: 2",
                "error_codes": [65001],
            },
            403,
            "FORBIDDEN",
            "AADSTS65001",
        ),
        (
            {"error": "invalid_client", "error_description": "AADSTS700213: No matching federated identity record."},
            403,
            "FORBIDDEN",
            "AADSTS700213",
        ),
        (
            {
                "error": "invalid_grant",
                "error_description": "AADSTS500133: Assertion is not within its valid time range.",
                "error_codes": [500133],
            },
            401,
            "UNAUTHORIZED",
            "AADSTS500133",
        ),
        ({}, 403, "FORBIDDEN", "error: unknown_error"),
    ],
    ids=["consent-missing", "federation-missing", "expired-user-token", "empty-result"],
)
async def test_entra_errors_are_mapped_with_the_entra_code_in_details(
    result: dict[str, Any], status: int, code: str, entra_code: str
) -> None:
    """Covers: FR-12, SEC-03 (VAL-U09)."""
    with pytest.raises(ApiError) as caught:
        await provider(FakeMsalApp(result)).token_for(caller(), COMMIT_SCOPE)

    assert caught.value.status == status
    assert caught.value.error == code
    assert entra_code in caught.value.details
    if status == 401:
        assert caught.value.headers == {"WWW-Authenticate": "Bearer"}
    assert all("Trace ID" not in detail for detail in caught.value.details)


async def test_exceptions_during_the_exchange_map_to_502() -> None:
    """Covers: FR-12, NFR-03 (VAL-C03)."""
    app = FakeMsalApp(error=ConnectionError("login.microsoftonline.com unreachable"))

    with pytest.raises(ApiError) as caught:
        await provider(app).token_for(caller(), COMMIT_SCOPE)

    assert caught.value.status == 502
    assert caught.value.error == "UPSTREAM_ERROR"
    assert caught.value.details == ["ConnectionError: login.microsoftonline.com unreachable"]


async def test_missing_obo_configuration_maps_to_500_without_building_msal() -> None:
    """Covers: SEC-01 (VAL-C01)."""
    built: list[bool] = []
    obo = MsalOboProvider(entra_settings(ui_client_id="", api_app_id_uri=""), app_factory=lambda: built.append(True))

    with pytest.raises(ApiError) as caught:
        await obo.token_for(caller(), COMMIT_SCOPE)

    assert caught.value.status == 500
    assert caught.value.details == ["Missing UI_CLIENT_ID, API_APP_ID_URI."]
    assert built == []


async def test_a_caller_without_a_token_cannot_use_obo() -> None:
    """Covers: SEC-03 (VAL-U09)."""
    app = FakeMsalApp()

    with pytest.raises(ApiError) as caught:
        await provider(app).token_for(caller(token=None), COMMIT_SCOPE)

    assert caught.value.status == 401
    assert app.obo_calls == []


async def test_dev_auth_uses_no_token() -> None:
    """Covers: NFR-07 (VAL-I01)."""
    assert await NoTokenProvider().token_for(caller(), COMMIT_SCOPE) is None


def test_confidential_client_uses_a_federated_managed_identity_assertion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: SEC-01, SEC-02 (VAL-C02)."""
    created: dict[str, Any] = {}

    class RecordingClient:
        def __init__(self, client_id: str, **kwargs: Any) -> None:
            created.update(client_id=client_id, **kwargs)

    monkeypatch.setattr(msal, "ConfidentialClientApplication", RecordingClient)
    credential = FakeCredential()
    obo = MsalOboProvider(entra_settings(), credential=credential)

    obo._build_app()

    assert created["client_id"] == entra_settings().ui_client_id
    assert created["authority"] == f"https://login.microsoftonline.com/{TENANT_ID}"
    assert set(created["client_credential"]) == {"client_assertion"}  # no client secret exists
    assertion = created["client_credential"]["client_assertion"]
    assert callable(assertion)
    assert assertion() == "managed-identity-assertion"
    assert credential.scopes == ["api://AzureADTokenExchange/.default"]


def test_client_assertion_comes_from_the_ui_managed_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: SEC-01, SEC-02 (VAL-C02)."""
    import azure.identity

    seen: list[str | None] = []

    class RecordingCredential(FakeCredential):
        def __init__(self, client_id: str | None = None) -> None:
            super().__init__()
            seen.append(client_id)

    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", RecordingCredential)

    assert MsalOboProvider(entra_settings())._client_assertion() == "managed-identity-assertion"
    assert seen == [ID_UI_CLIENT_ID]
