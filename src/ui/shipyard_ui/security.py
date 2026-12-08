"""User authentication for the BFF routes (Specification/06-interfaces.md sections 1.5 and 4.1).

Every ``/api/*`` route except ``/api/config`` needs a delegated user token for the ``shipyard-ui``
API with scope ``user_impersonation``; some routes also need an app role (``Planner`` or
``SafetyOfficer``). ``AUTH_MODE=dev`` replaces the token check with ``auth.dev_principal()``.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from shipyard_common.auth import AuthError, Principal, TokenValidator, dev_principal, require_delegated
from shipyard_common.config import Settings

from .errors import ApiError

USER_SCOPE = "user_impersonation"
PLANNER = "Planner"
SAFETY_OFFICER = "SafetyOfficer"


@dataclass(frozen=True)
class Caller:
    """The signed-in user of a request. ``token`` is the raw bearer token (``None`` with dev auth)."""

    principal: Principal
    token: str | None


def auth_error(exc: AuthError) -> ApiError:
    if exc.status == 401:
        return ApiError(401, "UNAUTHORIZED", exc.message, headers={"WWW-Authenticate": "Bearer"})
    return ApiError(403, "FORBIDDEN", exc.message)


class Authenticator:
    def __init__(self, settings: Settings, validator: TokenValidator | None = None) -> None:
        self.settings = settings
        self._validator = validator
        self._lock = threading.Lock()

    def _get_validator(self) -> TokenValidator:
        # Created on first use so the app starts (and serves /healthz and the SPA) even when misconfigured.
        if self._validator is None:
            with self._lock:
                if self._validator is None:
                    try:
                        self._validator = TokenValidator(self.settings.tenant_id, self.settings.audiences)
                    except ValueError as exc:
                        raise ApiError(
                            500,
                            "INTERNAL",
                            "Token validation is not configured",
                            ["Set AZURE_TENANT_ID and API_AUDIENCE."],
                        ) from exc
        return self._validator

    async def authenticate(self, authorization: str | None, role: str | None) -> Caller:
        if self.settings.dev_auth:
            principal, token = dev_principal(), None
        else:
            validator = self._get_validator()
            try:
                # The JWKS lookup of PyJWKClient is blocking (cached after the first call).
                principal = await asyncio.to_thread(validator.validate, authorization)
            except AuthError as exc:
                raise auth_error(exc) from exc
            token = (authorization or "")[7:].strip()
        try:
            if role:
                require_delegated(principal, USER_SCOPE, role)
            elif not principal.delegated:
                raise AuthError(403, "Delegated user token required; app-only tokens are not accepted")
            elif USER_SCOPE not in principal.scopes:
                raise AuthError(403, f"Missing scope {USER_SCOPE}")
        except AuthError as exc:
            raise auth_error(exc) from exc
        return Caller(principal=principal, token=token)


def _caller_dependency(role: str | None):
    async def dependency(request: Request) -> Caller:
        authenticator: Authenticator = request.app.state.services.authenticator
        return await authenticator.authenticate(request.headers.get("authorization"), role)

    return dependency


SignedIn = Annotated[Caller, Depends(_caller_dependency(None))]
PlannerUser = Annotated[Caller, Depends(_caller_dependency(PLANNER))]
SafetyOfficerUser = Annotated[Caller, Depends(_caller_dependency(SAFETY_OFFICER))]
