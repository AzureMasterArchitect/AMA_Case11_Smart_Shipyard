"""Microsoft Entra access-token validation shared by the Commit API, PTW simulator, yard tools and
the Design-Change Impact Agent (SEC-03, SEC-04, SEC-08, SEC-09).

* 401: missing, malformed, expired or wrongly signed token, or wrong issuer/audience.
* 403: valid token without the required delegated scope + app role, or an unexpected caller.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import jwt


class AuthError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Principal:
    object_id: str
    name: str
    tenant_id: str
    client_id: str
    delegated: bool
    scopes: frozenset[str] = field(default_factory=frozenset)
    roles: frozenset[str] = field(default_factory=frozenset)
    claims: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


class TokenValidator:
    """Validates RS256 Entra tokens (v1 or v2) for one API.

    ``audiences`` holds the accepted ``aud`` values (client ID and/or application ID URI).
    Tests pass ``signing_key`` instead of fetching the tenant JWKS.
    """

    def __init__(
        self,
        tenant_id: str,
        audiences: list[str],
        *,
        signing_key: Any | None = None,
        leeway_seconds: int = 60,
    ) -> None:
        if not tenant_id or not [a for a in audiences if a]:
            raise ValueError("tenant_id and at least one audience are required")
        self.tenant_id = tenant_id
        self.audiences = [a for a in audiences if a]
        self.issuers = [f"https://login.microsoftonline.com/{tenant_id}/v2.0", f"https://sts.windows.net/{tenant_id}/"]
        self.leeway = leeway_seconds
        self._signing_key = signing_key
        self._jwks = (
            None
            if signing_key is not None
            else jwt.PyJWKClient(
                f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys", cache_keys=True, lifespan=3600
            )
        )

    def validate(self, authorization: str | None) -> Principal:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise AuthError(401, "Missing bearer token")
        token = authorization[7:].strip()
        try:
            key = self._signing_key if self._signing_key is not None else self._jwks.get_signing_key_from_jwt(token).key  # type: ignore[union-attr]
            claims = jwt.decode(
                token,
                key=key,
                algorithms=["RS256"],
                audience=self.audiences,
                issuer=self.issuers,
                leeway=self.leeway,
                options={"require": ["exp", "iat", "aud", "iss"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthError(401, f"Invalid token: {exc}") from exc
        if claims.get("tid") and claims["tid"] != self.tenant_id:
            raise AuthError(401, "Invalid token: wrong tenant")
        scopes = frozenset(str(claims.get("scp", "")).split())
        return Principal(
            object_id=str(claims.get("oid", "")),
            name=str(
                claims.get("name") or claims.get("preferred_username") or claims.get("upn") or claims.get("oid", "")
            ),
            tenant_id=str(claims.get("tid", "")),
            client_id=str(claims.get("azp") or claims.get("appid") or ""),
            delegated="scp" in claims,
            scopes=scopes,
            roles=frozenset(claims.get("roles") or []),
            claims=claims,
        )


def require_delegated(principal: Principal, scope: str, role: str) -> None:
    """A user token with the scope and app role (SEC-03/SEC-04). App-only tokens are rejected with 403."""
    if not principal.delegated:
        raise AuthError(403, "Delegated user token required; app-only tokens are not accepted")
    if scope not in principal.scopes:
        raise AuthError(403, f"Missing scope {scope}")
    if role not in principal.roles:
        raise AuthError(403, f"Missing app role {role}")


def require_client(principal: Principal, allowed_client_ids: list[str]) -> None:
    """Only the listed caller identities (e.g. the Orchestrator managed identity) are accepted (SEC-09)."""
    if principal.client_id not in {c for c in allowed_client_ids if c}:
        raise AuthError(403, "Caller identity is not allowed")


def require_app_role(principal: Principal, role: str) -> None:
    """An app-only (managed identity) token that carries the app role, e.g. ``Impact.Read`` (SEC-05, SEC-09)."""
    if principal.delegated:
        raise AuthError(403, "App-only token required")
    if role not in principal.roles:
        raise AuthError(403, f"Missing app role {role}")


def dev_principal() -> Principal:
    """Fixed principal for ``AUTH_MODE=dev`` (local only; refused with ``DATA_BACKEND=azure``)."""
    return Principal(
        object_id="00000000-0000-0000-0000-00000000d0d0",
        name="Local Developer (dev auth)",
        tenant_id="local",
        client_id="local-dev",
        delegated=True,
        scopes=frozenset({"user_impersonation", "Schedule.Commit", "Permit.Issue"}),
        roles=frozenset({"Planner", "SafetyOfficer"}),
    )
