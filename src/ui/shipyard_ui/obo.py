"""On-behalf-of (OBO) token exchange for the Commit API (Specification/06-interfaces.md section 4.2).

The ``shipyard-ui`` application has no client secret. It trusts the managed identity ``id-ui``
through a federated identity credential (ADR-07), so the client assertion is a managed identity
token for ``api://AzureADTokenExchange``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from collections.abc import Callable
from typing import Any, Protocol

from shipyard_common.config import Settings

from .errors import ApiError
from .security import Caller

log = logging.getLogger("shipyard.ui.obo")

TOKEN_EXCHANGE_SCOPE = "api://AzureADTokenExchange/.default"  # noqa: S105 (a scope, not a secret)
COMMIT_SCOPE = "Schedule.Commit"
PERMIT_SCOPE = "Permit.Issue"
# AADSTS500133: the user assertion is not within its valid time range (expired user token).
EXPIRED_ASSERTION = "AADSTS500133"


class OboProvider(Protocol):
    async def token_for(self, caller: Caller, scope: str) -> str | None:
        """Access token for the Commit API with ``<API_APP_ID_URI>/<scope>``, or ``None`` without auth."""
        ...


class NoTokenProvider:
    """``AUTH_MODE=dev``: the local Commit API also runs with dev auth and is called without a token."""

    async def token_for(self, caller: Caller, scope: str) -> str | None:
        return None


def entra_error(result: dict[str, Any]) -> ApiError:
    """Maps an MSAL error result to 401 (expired user token) or 403 with the Entra error code in ``details``."""
    error = str(result.get("error") or "unknown_error")
    description = str(result.get("error_description") or "")
    codes = re.findall(r"AADSTS\d+", description)
    codes += [f"AADSTS{c}" for c in result.get("error_codes") or [] if str(c).isdigit()]
    codes = list(dict.fromkeys(codes))
    details = [f"error: {error}", *codes]
    first_line = description.strip().splitlines()[0][:300] if description.strip() else ""
    if first_line:
        details.append(first_line)
    if EXPIRED_ASSERTION in codes:
        return ApiError(
            401,
            "UNAUTHORIZED",
            "The user token has expired; sign in again",
            details,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return ApiError(403, "FORBIDDEN", "Microsoft Entra refused the on-behalf-of token exchange", details)


class MsalOboProvider:
    """MSAL Python confidential client with a federated (managed identity) client assertion.

    MSAL's in-memory token cache is used: ``acquire_token_on_behalf_of`` always calls Entra, so a
    cached token of the same user (matched by object ID and tenant) is tried first with
    ``acquire_token_silent``.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        app_factory: Callable[[], Any] | None = None,
        credential: Any | None = None,
    ) -> None:
        self.settings = settings
        self._factory = app_factory or self._build_app
        self._credential = credential
        self._app: Any | None = None
        self._lock = threading.Lock()

    def scope_uri(self, scope: str) -> str:
        return f"{self.settings.api_app_id_uri.rstrip('/')}/{scope}"

    async def token_for(self, caller: Caller, scope: str) -> str | None:
        if not caller.token:
            raise ApiError(401, "UNAUTHORIZED", "A user token is required", headers={"WWW-Authenticate": "Bearer"})
        scopes = [self.scope_uri(scope)]
        try:
            result = await asyncio.to_thread(self._acquire, caller, scopes)
        except ApiError:
            raise
        except Exception as exc:  # network failure, managed identity unavailable, authority discovery, ...
            log.warning("On-behalf-of token exchange for %s failed: %s", scope, type(exc).__name__)
            raise ApiError(
                502,
                "UPSTREAM_ERROR",
                "On-behalf-of token exchange failed",
                [f"{type(exc).__name__}: {str(exc)[:300]}"],
            ) from exc
        if result and result.get("access_token"):
            return str(result["access_token"])
        log.warning("Entra refused the on-behalf-of exchange for %s: %s", scope, (result or {}).get("error"))
        raise entra_error(result or {})

    # -- blocking helpers (run in a worker thread) -------------------------------------------
    def _client(self) -> Any:
        with self._lock:
            if self._app is None:
                missing = [
                    name
                    for name, value in (
                        ("UI_CLIENT_ID", self.settings.ui_client_id),
                        ("AZURE_TENANT_ID", self.settings.tenant_id),
                        ("API_APP_ID_URI", self.settings.api_app_id_uri),
                    )
                    if not value
                ]
                if missing:
                    raise ApiError(
                        500,
                        "INTERNAL",
                        "On-behalf-of token exchange is not configured",
                        [f"Missing {', '.join(missing)}."],
                    )
                self._app = self._factory()
            return self._app

    def _build_app(self) -> Any:
        import msal

        return msal.ConfidentialClientApplication(
            self.settings.ui_client_id,
            authority=f"https://login.microsoftonline.com/{self.settings.tenant_id}",
            client_credential={"client_assertion": self._client_assertion},
        )

    def _client_assertion(self) -> str:
        if self._credential is None:
            from azure.identity import ManagedIdentityCredential

            self._credential = ManagedIdentityCredential(client_id=self.settings.azure_client_id or None)
        return self._credential.get_token(TOKEN_EXCHANGE_SCOPE).token

    @staticmethod
    def _cached_account(app: Any, caller: Caller) -> dict[str, Any] | None:
        oid, tid = caller.principal.object_id, caller.principal.tenant_id
        if not oid:
            return None
        for account in app.get_accounts():
            if account.get("home_account_id") == f"{oid}.{tid}" or account.get("local_account_id") == oid:
                return account
        return None

    def _acquire(self, caller: Caller, scopes: list[str]) -> dict[str, Any]:
        app = self._client()
        account = self._cached_account(app, caller)
        if account is not None:
            cached = app.acquire_token_silent(scopes, account=account)
            if cached and cached.get("access_token"):
                return cached
        return app.acquire_token_on_behalf_of(caller.token, scopes)
