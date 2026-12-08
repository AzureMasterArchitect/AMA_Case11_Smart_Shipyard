"""HTTP layer shared by the Azure Functions app (``function_app.py``) and the local ASGI app (``local_app.py``).

Per route it validates the caller's token (06 section 7 table, SEC-03/SEC-04), parses the body into the contract,
calls ``CommitService`` and maps every failure to an ``ErrorResponse`` (06 section 1.3). ``AUTH_MODE=dev`` replaces
the token check by ``auth.dev_principal()``.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from shipyard_common import telemetry
from shipyard_common.auth import AuthError, Principal, TokenValidator, dev_principal, require_delegated
from shipyard_common.config import Settings, get_settings
from shipyard_common.contracts import CommitRequest, ErrorResponse, PermitIssueRequest

from commit_api.service import CommitError, CommitService, build_service

log = logging.getLogger("commit_api")

SERVICE_NAME = "commit-api"
# (delegated scope, app role) per route.
PLANNER = ("Schedule.Commit", "Planner")
SAFETY_OFFICER = ("Permit.Issue", "SafetyOfficer")

Headers = Mapping[str, str] | None
Body = bytes | str | dict[str, Any] | None


@dataclass(frozen=True)
class HttpResult:
    status: int
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)

    def text(self) -> str:
        return json.dumps(self.body)


def error_result(status: int, code: str, message: str, details: list[str] | None = None) -> HttpResult:
    body = ErrorResponse(error=code, message=message, details=details or [], trace_id=telemetry.current_trace_id())
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    return HttpResult(status, body.dump(), headers)


def _header(headers: Headers, name: str) -> str | None:
    for key, value in (headers or {}).items():
        if key.lower() == name:
            return value
    return None


@contextmanager
def incoming_trace(headers: Headers) -> Iterator[None]:
    """Continues the caller's W3C trace (``traceparent``, ``baggage``) when no span is active yet (NFR-06)."""
    from opentelemetry import context, propagate, trace

    carrier = {key.lower(): value for key, value in (headers or {}).items()}
    if "traceparent" not in carrier or trace.get_current_span().get_span_context().is_valid:
        yield
        return
    token = context.attach(propagate.extract(carrier))
    try:
        yield
    finally:
        context.detach(token)


def parse_body(body: Body) -> dict[str, Any]:
    if isinstance(body, dict):
        return body
    if body is None or (isinstance(body, bytes | str) and not body.strip()):
        raise CommitError(400, "INVALID_REQUEST", "The request body must be a JSON object.")
    try:
        parsed = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise CommitError(400, "INVALID_REQUEST", "The request body is not valid JSON.") from None
    if not isinstance(parsed, dict):
        raise CommitError(400, "INVALID_REQUEST", "The request body must be a JSON object.")
    return parsed


def _validation_details(exc: ValidationError) -> list[str]:
    details = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ())) or "body"
        details.append(f"{location}: {error.get('msg', 'invalid')}")
    return details


class CommitApi:
    """Route handlers returning ``HttpResult``; the transport (Functions or ASGI) only converts requests/responses."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        service: CommitService | None = None,
        validator: TokenValidator | None = None,
        service_factory: Callable[[Settings], CommitService] | None = None,
    ) -> None:
        self._settings = settings
        self._service = service
        self._validator = validator
        self._service_factory = service_factory or build_service
        self._lock = threading.Lock()

    @property
    def settings(self) -> Settings:
        if self._settings is None:
            self._settings = get_settings()
        return self._settings

    def service(self) -> CommitService:
        with self._lock:
            if self._service is None:
                self._service = self._service_factory(self.settings)
            return self._service

    def validator(self) -> TokenValidator:
        with self._lock:
            if self._validator is None:
                try:
                    self._validator = TokenValidator(self.settings.tenant_id, self.settings.audiences)
                except ValueError:
                    log.error("Token validation is not configured: set AZURE_TENANT_ID and API_AUDIENCE")
                    raise CommitError(500, "INTERNAL", "Token validation is not configured.") from None
            return self._validator

    def authorize(self, authorization: str | None, permission: tuple[str, str]) -> Principal:
        """401 for a missing or invalid token, 403 without the delegated scope + app role (app-only tokens)."""
        if self.settings.dev_auth:
            return dev_principal()
        principal = self.validator().validate(authorization)
        require_delegated(principal, *permission)
        return principal

    # ------------------------------------------------------------------
    # Routes (06 section 7)
    # ------------------------------------------------------------------
    def commit(self, body: Body, headers: Headers) -> HttpResult:
        """``POST /api/commit``."""

        def run(principal: Principal) -> HttpResult:
            request = CommitRequest.model_validate(parse_body(body))
            return HttpResult(200, self.service().commit(request, principal).dump())

        return self._handle(headers, PLANNER, run)

    def ledger(self, run_id: str, headers: Headers) -> HttpResult:
        """``GET /api/runs/{runId}/ledger``."""
        return self._handle(
            headers, PLANNER, lambda _principal: HttpResult(200, self.service().ledger_rows(run_id).dump())
        )

    def reset(self, headers: Headers) -> HttpResult:
        """``POST /api/reset``."""
        return self._handle(headers, PLANNER, lambda principal: HttpResult(200, self.service().reset(principal).dump()))

    def issue_permit(self, body: Body, headers: Headers) -> HttpResult:
        """``POST /api/ptw/permits``."""

        def run(principal: Principal) -> HttpResult:
            request = PermitIssueRequest.model_validate(parse_body(body))
            return HttpResult(201, self.service().issue_permit(request, principal).dump())

        return self._handle(headers, SAFETY_OFFICER, run)

    def health(self) -> HttpResult:
        """``GET /api/health`` (anonymous). Derived from the settings, so it never touches Cosmos DB or SQL."""
        local = self.settings.local_data
        return HttpResult(
            200, {"status": "ok", "store": "local" if local else "cosmos", "ledger": "sqlite" if local else "sql"}
        )

    def _handle(
        self, headers: Headers, permission: tuple[str, str], run: Callable[[Principal], HttpResult]
    ) -> HttpResult:
        with incoming_trace(headers):
            try:
                principal = self.authorize(_header(headers, "authorization"), permission)
                return run(principal)
            except AuthError as exc:
                code = "UNAUTHORIZED" if exc.status == 401 else "FORBIDDEN"
                log.info("Request rejected with %s: %s", exc.status, exc.message)
                return error_result(exc.status, code, exc.message)
            except ValidationError as exc:
                return error_result(
                    400, "INVALID_REQUEST", "The request does not match the contract.", _validation_details(exc)
                )
            except CommitError as exc:
                return error_result(exc.status, exc.code, exc.message, exc.details)
            except Exception:
                log.exception("Unexpected error (trace %s)", telemetry.current_trace_id())
                return error_result(500, "INTERNAL", "An unexpected error occurred.")
