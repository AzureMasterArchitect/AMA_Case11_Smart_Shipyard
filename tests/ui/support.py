"""Test doubles for the control-tower BFF tests (offline; nothing is written to disk).

* ``FakeService``: a recording fake of the Orchestrator API or the Commit API behind ``httpx.MockTransport``.
* ``Tokens``: RS256 user and app-only tokens signed with a local key (``TokenValidator(signing_key=...)``).
* ``FakeObo``: records on-behalf-of requests and returns a fixed token per scope.
"""

from __future__ import annotations

import inspect
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from shipyard_common.auth import TokenValidator
from shipyard_common.config import Settings
from shipyard_common.contracts import CommitResponse, ErrorResponse, LedgerRow, RunAccepted
from shipyard_ui.security import Caller

TENANT_ID = "11111111-1111-1111-1111-111111111111"
UI_CLIENT_ID = "22222222-2222-2222-2222-222222222222"
UI_APP_ID_URI = f"api://{UI_CLIENT_ID}"
API_APP_ID_URI = "api://33333333-3333-3333-3333-333333333333"
ID_UI_CLIENT_ID = "44444444-4444-4444-4444-444444444444"
ORCHESTRATOR_URL = "http://orchestrator.test"
COMMIT_API_URL = "http://commit-api.test"

RUN_ID = "run-20261109-093000-ab12"
PROPOSAL_ID = "prop-20261109-093000-ab12"
COMMIT_ID = "cmt-20261109-093000-ab12"
RUN_ID_REGEX = r"^run-\d{8}-\d{6}-[0-9a-f]{4}$"

PLANNER_NAME = "Pat Planner"
PLANNER_OID = "7d1c6a52-0000-4000-8000-00000000a001"

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


# -- settings ---------------------------------------------------------------------------------
def dev_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "auth_mode": "dev",
        "data_backend": "local",
        "orchestrator_url": ORCHESTRATOR_URL,
        "commit_api_url": COMMIT_API_URL,
    }
    return Settings(**(values | overrides))


def entra_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "auth_mode": "entra",
        "data_backend": "azure",
        "tenant_id": TENANT_ID,
        "azure_client_id": ID_UI_CLIENT_ID,
        "api_audience": f"{UI_APP_ID_URI},{UI_CLIENT_ID}",
        "ui_client_id": UI_CLIENT_ID,
        "ui_app_id_uri": UI_APP_ID_URI,
        "api_app_id_uri": API_APP_ID_URI,
        "orchestrator_url": ORCHESTRATOR_URL,
        "commit_api_url": COMMIT_API_URL,
    }
    return Settings(**(values | overrides))


# -- downstream fakes -----------------------------------------------------------------------------
def reply(status: int, body: Any = None, *, content: bytes | None = None, headers: dict[str, str] | None = None):
    """A handler that answers with a fresh response each time."""

    def handler(request: httpx.Request) -> httpx.Response:
        if content is not None:
            return httpx.Response(status, content=content, headers=headers)
        return httpx.Response(status, json=body, headers=headers)

    return handler


def error(status: int, code: str, message: str, details: list[str] | None = None) -> Handler:
    body = ErrorResponse(error=code, message=message, details=details or [], trace_id="0" * 32).dump()
    return reply(status, body)


def fail(exc_type: type[httpx.TransportError], message: str = "simulated failure") -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_type(message, request=request)

    return handler


class FakeService:
    """Answers from a route table ``(METHOD, path) -> handlers`` and records every request.

    With several handlers per route they are used in order and the last one repeats. ``journal`` is
    shared by all fakes of a test, so the order of calls across services can be asserted.
    """

    def __init__(self, name: str, journal: list[str]) -> None:
        self.name = name
        self.journal = journal
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], list[Handler]] = {}

    def on(self, method: str, path: str, *handlers: Handler) -> FakeService:
        self.routes[(method, path)] = list(handlers)
        return self

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.journal.append(f"{self.name} {request.method} {request.url.path}")
        handlers = self.routes.get((request.method, request.url.path))
        if not handlers:
            return httpx.Response(404, json=ErrorResponse(error="NOT_FOUND", message="No such route").dump())
        handler = handlers.pop(0) if len(handlers) > 1 else handlers[0]
        result = handler(request)
        if inspect.isawaitable(result):
            result = await result
        return result

    @cached_property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def calls(self, method: str, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and r.url.path == path]


def body(request: httpx.Request) -> Any:
    return json.loads(request.content) if request.content else None


# -- canned downstream bodies -------------------------------------------------------------------
def run_accepted(run_id: str) -> dict[str, Any]:
    return RunAccepted(run_id=run_id, status="RUNNING", events_url=f"/runs/{run_id}/events").dump()


def run_view(run_id: str = RUN_ID, status: str = "AWAITING_DECISION") -> dict[str, Any]:
    return {
        "run": {
            "id": run_id,
            "runId": run_id,
            "docType": "run",
            "changeOrderId": "CO-117",
            "hullId": "H-2601",
            "status": status,
            "stage": "planner_commits",
            "createdAt": "2026-11-09T09:30:00Z",
            "updatedAt": "2026-11-09T09:30:40Z",
            "proposalId": PROPOSAL_ID,
            "daysAtRisk": 11,
            "lastSeq": 30,
        },
        "proposal": None,
    }


def ledger_rows(run_id: str = RUN_ID, decision: str = "APPROVE") -> list[dict[str, Any]]:
    entries = [("PROPOSAL", "agent", "risk-agent", "Delivery Risk Agent")]
    if decision == "APPROVE":
        entries += [("APPROVAL", "user", PLANNER_OID, PLANNER_NAME), ("COMMIT", "service", "commit-api", "Commit API")]
    else:
        entries += [("REJECTION", "user", PLANNER_OID, PLANNER_NAME)]
    rows = []
    for index, (entry_type, actor_type, actor_id, actor_name) in enumerate(entries, start=1):
        row = LedgerRow(
            entry_id=index,
            run_id=run_id,
            entry_type=entry_type,  # type: ignore[arg-type]
            hull_id="H-2601",
            change_order_id="CO-117",
            proposal_id=PROPOSAL_ID,
            option_id="OPT-1" if decision == "APPROVE" else None,
            actor_type=actor_type,  # type: ignore[arg-type]
            actor_id=actor_id,
            actor_name=actor_name,
            payload_hash=f"{index:064x}",
            payload=json.dumps({"entry": entry_type}),
            ledger_transaction_id=1000 + index,
            ledger_sequence_number=index - 1,
        )
        rows.append(row.dump())
    return rows


def commit_response(
    run_id: str = RUN_ID, decision: str = "APPROVE", *, idempotent_replay: bool = False
) -> dict[str, Any]:
    approve = decision == "APPROVE"
    return CommitResponse(
        commit_id="cmt-" + run_id.removeprefix("run-"),
        run_id=run_id,
        proposal_id=PROPOSAL_ID,
        option_id="OPT-1" if approve else None,
        decision=decision,  # type: ignore[arg-type]
        schedule_version=2 if approve else None,
        hull_status="amber" if approve else "red",
        ledger=[LedgerRow.model_validate(row) for row in ledger_rows(run_id, decision)],
        idempotent_replay=idempotent_replay,
    ).dump()


def decision_body(decision: str = "APPROVE", option_id: str | None = "OPT-1", comment: str = "") -> dict[str, Any]:
    return {"proposalId": PROPOSAL_ID, "optionId": option_id, "decision": decision, "comment": comment}


def permit_body(**overrides: Any) -> dict[str, Any]:
    values = {
        "zone": "DOCK-1/ER",
        "permitType": "HOT_WORK",
        "validFrom": "2026-11-28",
        "validTo": "2026-12-04",
        "runId": RUN_ID,
    }
    return values | overrides


def sse_frame(seq: int, event_type: str, stage: str = "change_lands", **data: Any) -> bytes:
    event = {
        "type": event_type,
        "runId": RUN_ID,
        "seq": seq,
        "ts": "2026-11-09T09:30:00Z",
        "agent": "orchestrator",
        "level": "info",
        "stage": stage,
        "title": event_type,
        "detail": "",
        "evidence": [],
        "data": data,
    }
    return f"id: {seq}\nevent: {event_type}\ndata: {json.dumps(event, separators=(',', ':'))}\n\n".encode()


@dataclass
class Backend:
    """The Orchestrator and the Commit API of one test, with a shared call journal."""

    journal: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.orchestrator = FakeService("orchestrator", self.journal)
        self.commit = FakeService("commit", self.journal)
        self.install_defaults()

    def install_defaults(self) -> None:
        def accept_run(request: httpx.Request) -> httpx.Response:
            return httpx.Response(202, json=run_accepted(body(request)["runId"]))

        self.orchestrator.on("POST", "/runs", accept_run)
        self.orchestrator.on("GET", f"/runs/{RUN_ID}", reply(200, run_view()))
        self.orchestrator.on("POST", f"/runs/{RUN_ID}/decision", reply(202, {"runId": RUN_ID, "status": "RUNNING"}))
        self.orchestrator.on(
            "GET",
            f"/runs/{RUN_ID}/events",
            reply(
                200,
                content=sse_frame(0, "run.started") + b": ping\n\n" + sse_frame(1, "agent.message"),
                headers={"content-type": "text/event-stream"},
            ),
        )
        self.orchestrator.on("GET", "/yard", reply(200, {"hullId": "H-2601", "scheduleVersion": 1}))
        self.orchestrator.on("POST", "/warmup", reply(200, {"ok": True, "components": []}))
        self.commit.on("POST", "/api/commit", reply(200, commit_response()))
        self.commit.on("GET", f"/api/runs/{RUN_ID}/ledger", reply(200, {"runId": RUN_ID, "rows": ledger_rows()}))
        self.commit.on(
            "POST",
            "/api/reset",
            reply(200, {"containers": {"activities": 12}, "resetAt": "2026-11-09T10:00:00Z", "resetBy": PLANNER_NAME}),
        )
        self.commit.on("POST", "/api/ptw/permits", reply(201, {"permitId": "PTW-0460", "status": "ACTIVE"}))


# -- identity fakes ------------------------------------------------------------------------------
class FakeObo:
    """Stands in for the MSAL on-behalf-of exchange: ``obo:<scope>`` tokens, every request recorded."""

    def __init__(self) -> None:
        self.requests: list[tuple[Caller, str]] = []
        self.error: Exception | None = None

    async def token_for(self, caller: Caller, scope: str) -> str | None:
        self.requests.append((caller, scope))
        if self.error is not None:
            raise self.error
        return f"obo:{scope}"


class Tokens:
    """Signs Entra-like RS256 access tokens for the ``shipyard-ui`` API with a local key."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._other_key: rsa.RSAPrivateKey | None = None

    def validator(self) -> TokenValidator:
        return TokenValidator(TENANT_ID, [UI_APP_ID_URI, UI_CLIENT_ID], signing_key=self.key.public_key())

    @property
    def other_key(self) -> rsa.RSAPrivateKey:
        if self._other_key is None:
            self._other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return self._other_key

    def user(
        self,
        roles: Iterable[str] = ("Planner",),
        scp: str = "user_impersonation",
        *,
        name: str = PLANNER_NAME,
        oid: str = PLANNER_OID,
        **claims: Any,
    ) -> str:
        return self.sign({"scp": scp, "roles": list(roles), "name": name, "oid": oid, **claims})

    def app_only(self, roles: Iterable[str] = ("Planner",), **claims: Any) -> str:
        return self.sign({"roles": list(roles), "oid": str(uuid.uuid4()), "idtyp": "app", **claims})

    def sign(self, claims: dict[str, Any], *, key: rsa.RSAPrivateKey | None = None) -> str:
        now = int(time.time())
        payload = {
            "aud": UI_APP_ID_URI,
            "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
            "tid": TENANT_ID,
            "azp": UI_CLIENT_ID,
            "iat": now,
            "nbf": now,
            "exp": now + 3600,
            **claims,
        }
        return jwt.encode(payload, key or self.key, algorithm="RS256", headers={"kid": "test"})

    @staticmethod
    def header(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}
