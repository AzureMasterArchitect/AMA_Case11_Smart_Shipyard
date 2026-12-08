"""Schedule Commit API and PTW simulator logic (component C11, Specification/06-interfaces.md section 7).

``CommitService`` implements the commit algorithm (section 7.1), the ledger read, the demo reset (section 7.2) and
the permit issue (section 7.3) over a ``Store`` and a ``Ledger``. Authorization (delegated scope + app role per
route, SEC-03/SEC-04) is enforced by the HTTP layer (``commit_api.handlers``); in-process callers pass an already
authorized ``Principal``.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from shipyard_common import scheduling, telemetry
from shipyard_common.auth import Principal
from shipyard_common.config import Settings, get_settings
from shipyard_common.contracts import (
    RUN_ID_PATTERN,
    Activity,
    CommitRequest,
    CommitResponse,
    Hull,
    LedgerResponse,
    LedgerRow,
    Permit,
    PermitIssueRequest,
    Proposal,
    RankedOption,
    ResetResponse,
    ScheduleVersion,
    VersionActivity,
)
from shipyard_common.store import Store, get_store, reseed

from commit_api.ledger import Ledger, LedgerConflict, SqliteLedger, SqlLedger, canonical_json, payload_hash

log = logging.getLogger("commit_api")

ORCHESTRATOR_ACTOR = "orchestrator"
FIRST_PERMIT_NUMBER = 450
_PERMIT_ID = re.compile(r"^PTW-(\d+)$")
_RUN_ID = re.compile(RUN_ID_PATTERN)
_PROPOSAL_KEYS = frozenset(
    key for name, field in Proposal.model_fields.items() for key in (name, field.alias) if key is not None
)


class CommitError(Exception):
    """An API error with its HTTP status and ``ErrorResponse`` code (06 section 1.3)."""

    def __init__(self, status: int, code: str, message: str, details: list[str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = list(details or [])


def commit_id_for(run_id: str) -> str:
    """``cmt-`` + run ID without ``run-`` (deterministic, so replays return the same ID)."""
    return "cmt-" + run_id.removeprefix("run-")


def _decision_entry(decision: str) -> str:
    return "APPROVAL" if decision == "APPROVE" else "REJECTION"


def _payload(row: LedgerRow) -> dict[str, Any]:
    return dict(json.loads(row.payload))


class CommitService:
    def __init__(self, store: Store, ledger: Ledger, settings: Settings) -> None:
        self.store = store
        self.ledger = ledger
        self.settings = settings

    # ------------------------------------------------------------------
    # Commit (06 section 7.1)
    # ------------------------------------------------------------------
    def commit(self, request: CommitRequest, principal: Principal, trace_id: str | None = None) -> CommitResponse:
        """Applies the planner's decision; repeating the call for the same run is idempotent (FR-12)."""
        attributes = {"shipyard.decision": request.decision, "shipyard.option_id": request.option_id or ""}
        with telemetry.run_context(request.run_id, "commit_api.commit", **attributes):
            return self._commit(request, principal, trace_id or telemetry.current_trace_id())

    def _commit(self, request: CommitRequest, principal: Principal, trace_id: str | None) -> CommitResponse:
        proposal_doc, proposal = self._load_proposal(request)
        rows = self.ledger.rows(request.run_id)
        if rows:
            return self._replay(request, proposal_doc, proposal, rows)

        approve = request.decision == "APPROVE"
        option = self._option(proposal, request.option_id) if approve else None
        hull_doc = self.store.get("hulls", proposal.hull_id, proposal.hull_id)
        if hull_doc is None:
            raise CommitError(404, "NOT_FOUND", f"Hull {proposal.hull_id} was not found.")
        hull = Hull.model_validate(hull_doc)
        if approve and hull.current_schedule_version != proposal.base_schedule_version:
            raise CommitError(
                409,
                "STALE_PROPOSAL",
                f"Hull {hull.hull_id} is at schedule version {hull.current_schedule_version}; "
                f"the proposal was built on version {proposal.base_schedule_version}.",
            )

        new_rows = self._decision_rows(request, principal, proposal, hull, option, trace_id)
        try:
            self.ledger.insert(new_rows)
        except LedgerConflict:
            rows = self.ledger.rows(request.run_id)
            if not rows:
                raise
            log.info("Concurrent commit for run %s won; continuing as a replay", request.run_id)
            return self._replay(request, proposal_doc, proposal, rows)

        rows = self.ledger.rows(request.run_id)
        commit_row = next((r for r in rows if r.entry_type == "COMMIT"), None)
        created_at = (commit_row.created_at_utc if commit_row else None) or datetime.now(UTC)
        if option is not None:
            version = hull.current_schedule_version + 1
            hull_status = scheduling.hull_status(option.late_days, proposal.days_at_risk)
            self._apply_approval(proposal_doc, proposal, option, version, hull_status, principal.name, created_at)
            return self._response(request, proposal, option.option_id, version, hull_status, rows, replay=False)
        self._apply_rejection(proposal_doc, proposal)
        return self._response(request, proposal, None, None, "red", rows, replay=False)

    def _load_proposal(self, request: CommitRequest) -> tuple[dict[str, Any], Proposal]:
        doc = self.store.get("proposals", request.proposal_id, request.run_id)
        if doc is None or doc.get("runId") != request.run_id:
            raise CommitError(
                404, "NOT_FOUND", f"Proposal {request.proposal_id} was not found for run {request.run_id}."
            )
        try:
            proposal = Proposal.model_validate({k: v for k, v in doc.items() if k in _PROPOSAL_KEYS})
        except ValidationError as exc:
            log.error("Stored proposal %s is invalid: %s", request.proposal_id, exc.error_count())
            raise CommitError(500, "INTERNAL", f"The stored proposal {request.proposal_id} is invalid.") from None
        return doc, proposal

    @staticmethod
    def _option(proposal: Proposal, option_id: str | None) -> RankedOption:
        known = [o.option_id for o in proposal.options]
        if not option_id:
            raise CommitError(400, "UNKNOWN_OPTION", "optionId is required for an approval.")
        option = next((o for o in proposal.options if o.option_id == option_id), None)
        if option is None:
            raise CommitError(
                400,
                "UNKNOWN_OPTION",
                f"Option {option_id} is not one of the proposal's options ({', '.join(known)}).",
            )
        return option

    def _decision_rows(
        self,
        request: CommitRequest,
        principal: Principal,
        proposal: Proposal,
        hull: Hull,
        option: RankedOption | None,
        trace_id: str | None,
    ) -> list[LedgerRow]:
        option_id = option.option_id if option else None
        selected = None
        if option is not None:
            selected = {
                "optionId": option.option_id,
                "rank": option.rank,
                "strategy": option.strategy,
                "daysRecovered": option.days_recovered,
                "lateDays": option.late_days,
                "addedCostUsd": option.added_cost_usd,
                "dockAdherence": option.dock_adherence,
                "dockBookingsChanged": option.dock_bookings_changed,
                "scoreUsd": option.score_usd,
                "projectedDeliveryDate": option.projected_delivery_date.isoformat(),
            }
        orchestrator_id = self.settings.agent_client_ids.get(ORCHESTRATOR_ACTOR) or ORCHESTRATOR_ACTOR
        user_id, user_name = principal.object_id[:64], principal.name[:256]

        def row(entry_type: str, row_option: str | None, actor: tuple[str, str, str], payload: dict) -> LedgerRow:
            canonical = canonical_json(payload)
            return LedgerRow(
                run_id=request.run_id,
                entry_type=entry_type,
                hull_id=proposal.hull_id,
                change_order_id=proposal.change_order_id,
                proposal_id=proposal.proposal_id,
                option_id=row_option,
                actor_type=actor[0],
                actor_id=actor[1],
                actor_name=actor[2],
                payload_hash=payload_hash(canonical),
                payload=canonical,
                trace_id=trace_id,
            )

        user = ("user", user_id, user_name)
        rows = [
            row(
                "PROPOSAL",
                option_id,
                ("agent", orchestrator_id, ORCHESTRATOR_ACTOR),
                {
                    "proposalId": proposal.proposal_id,
                    "runId": proposal.run_id,
                    "hullId": proposal.hull_id,
                    "changeOrderId": proposal.change_order_id,
                    "daysAtRisk": proposal.days_at_risk,
                    "baseScheduleVersion": proposal.base_schedule_version,
                    "optionIds": [o.option_id for o in proposal.options],
                    "selectedOption": selected,
                },
            ),
            row(
                _decision_entry(request.decision),
                option_id,
                user,
                {
                    "decision": request.decision,
                    "optionId": option_id,
                    "comment": request.comment,
                    "approver": {"oid": principal.object_id, "name": principal.name},
                },
            ),
        ]
        if option is not None:
            rows.append(
                row(
                    "COMMIT",
                    option_id,
                    user,
                    {
                        "commitId": commit_id_for(request.run_id),
                        "previousScheduleVersion": hull.current_schedule_version,
                        "scheduleVersion": hull.current_schedule_version + 1,
                        "hullStatus": scheduling.hull_status(option.late_days, proposal.days_at_risk),
                        "projectedDeliveryDate": option.projected_delivery_date.isoformat(),
                        "changes": [change.dump() for change in option.changes],
                    },
                )
            )
        return rows

    def _replay(
        self, request: CommitRequest, proposal_doc: dict[str, Any], proposal: Proposal, rows: list[LedgerRow]
    ) -> CommitResponse:
        decision_row = next((r for r in rows if r.entry_type in ("APPROVAL", "REJECTION")), None)
        approve = request.decision == "APPROVE"
        if (
            decision_row is None
            or decision_row.entry_type != _decision_entry(request.decision)
            or decision_row.proposal_id != request.proposal_id
            or (approve and decision_row.option_id != request.option_id)
        ):
            held = (
                f"{decision_row.entry_type} of {decision_row.option_id or 'the proposal'}"
                if decision_row
                else "an incomplete decision"
            )
            raise CommitError(
                409,
                "DECISION_CONFLICT",
                f"The ledger already holds a different decision for run {request.run_id}: {held}.",
            )
        if not approve:
            if proposal.status == "PENDING_DECISION":
                self._apply_rejection(proposal_doc, proposal)
            return self._response(request, proposal, None, None, "red", rows, replay=True)

        commit_row = next((r for r in rows if r.entry_type == "COMMIT"), None)
        if commit_row is None:
            raise CommitError(500, "INTERNAL", f"The ledger rows of run {request.run_id} are incomplete.")
        commit = _payload(commit_row)
        version, hull_status = int(commit["scheduleVersion"]), str(commit["hullStatus"])
        if proposal.status == "PENDING_DECISION":
            # A previous call failed after the ledger insert: re-apply the stored decision idempotently.
            option = self._option(proposal, decision_row.option_id)
            approver = _payload(decision_row).get("approver") or {}
            created_by = str(approver.get("name") or decision_row.actor_name)
            created_at = commit_row.created_at_utc or datetime.now(UTC)
            self._apply_approval(proposal_doc, proposal, option, version, hull_status, created_by, created_at)
        return self._response(request, proposal, decision_row.option_id, version, hull_status, rows, replay=True)

    def _apply_approval(
        self,
        proposal_doc: dict[str, Any],
        proposal: Proposal,
        option: RankedOption,
        version: int,
        hull_status: str,
        created_by: str,
        created_at: datetime,
    ) -> None:
        """Step 7 for an approval. Every write is an idempotent upsert; the proposal status is written last."""
        hull_id = proposal.hull_id
        hull_doc = self.store.get("hulls", hull_id, hull_id)
        if hull_doc is None:
            raise CommitError(404, "NOT_FOUND", f"Hull {hull_id} was not found.")
        current = int(hull_doc.get("currentScheduleVersion", 1))
        version_id = f"{hull_id}-v{version}"
        existing = self.store.get("scheduleVersions", version_id, hull_id)
        owned_elsewhere = existing is not None and existing.get("runId") != proposal.run_id
        if current in (version - 1, version) and not owned_elsewhere:
            scheduled = {s.activity_id: s for s in option.schedule}
            version_activities = []
            for doc in sorted(self.store.list("activities", {"hullId": hull_id}), key=lambda d: d["activityId"]):
                activity = Activity.model_validate(doc)
                planned = scheduled.get(activity.activity_id)
                start = planned.start_day if planned else activity.planned_start_day
                finish = planned.finish_day if planned else activity.planned_finish_day
                if (activity.planned_start_day, activity.planned_finish_day) != (start, finish):
                    self.store.upsert("activities", {**doc, "plannedStartDay": start, "plannedFinishDay": finish})
                version_activities.append(
                    VersionActivity(
                        activity_id=activity.activity_id,
                        start_day=start,
                        finish_day=finish,
                        overtime_days=planned.overtime_days if planned else 0,
                    )
                )
            schedule_version = ScheduleVersion(
                id=version_id,
                hull_id=hull_id,
                version=version,
                created_at=created_at,
                created_by=created_by,
                reason=f"{proposal.change_order_id} recovery: {option.option_id} {option.title}",
                run_id=proposal.run_id,
                proposal_id=proposal.proposal_id,
                option_id=option.option_id,
                activities=version_activities,
            )
            self.store.upsert("scheduleVersions", schedule_version.dump())
            self.store.upsert("hulls", {**hull_doc, "currentScheduleVersion": version, "status": hull_status})
        else:
            # Another commit moved the hull on in the meantime; never overwrite or roll back its schedule.
            log.warning(
                "Hull %s is at version %s (%s exists for another run: %s); not applying version %s of run %s",
                hull_id,
                current,
                version_id,
                owned_elsewhere,
                version,
                proposal.run_id,
            )
        self.store.upsert("proposals", {**proposal_doc, "status": "COMMITTED"})

    def _apply_rejection(self, proposal_doc: dict[str, Any], proposal: Proposal) -> None:
        """Step 7 for a rejection: the hull turns red and the schedule is unchanged."""
        hull_doc = self.store.get("hulls", proposal.hull_id, proposal.hull_id)
        if hull_doc is not None:
            self.store.upsert("hulls", {**hull_doc, "status": "red"})
        self.store.upsert("proposals", {**proposal_doc, "status": "REJECTED"})

    @staticmethod
    def _response(
        request: CommitRequest,
        proposal: Proposal,
        option_id: str | None,
        version: int | None,
        hull_status: str,
        rows: list[LedgerRow],
        *,
        replay: bool,
    ) -> CommitResponse:
        return CommitResponse(
            commit_id=commit_id_for(request.run_id),
            run_id=request.run_id,
            proposal_id=proposal.proposal_id,
            option_id=option_id,
            decision=request.decision,
            schedule_version=version,
            hull_status=hull_status,
            ledger=rows,
            idempotent_replay=replay,
        )

    # ------------------------------------------------------------------
    # Ledger read, reset (06 section 7.2) and permit issue (06 section 7.3)
    # ------------------------------------------------------------------
    def ledger_rows(self, run_id: str) -> LedgerResponse:
        """All ledger rows of a run (FR-15); an unknown run has no rows."""
        if not _RUN_ID.fullmatch(run_id):
            raise CommitError(400, "INVALID_REQUEST", "runId is not a valid run ID.", [f"runId: {RUN_ID_PATTERN}"])
        return LedgerResponse(run_id=run_id, rows=self.ledger.rows(run_id))

    def reset(self, principal: Principal) -> ResetResponse:
        """Restores the operational containers to the seed; proposals, runs and the ledger are kept (DATA-02)."""
        containers = reseed(self.store, self.settings.seed_dir)
        log.info("Demo reset by %s", principal.name)
        return ResetResponse(containers=containers, reset_at=datetime.now(UTC), reset_by=principal.name)

    def issue_permit(self, request: PermitIssueRequest, principal: Principal) -> Permit:
        """PTW simulator: issues a permit with the next free ID ``PTW-04nn`` (SEC-04)."""
        if request.valid_to < request.valid_from:
            raise CommitError(
                400, "INVALID_REQUEST", "validTo must not be before validFrom.", ["validTo: before validFrom"]
            )
        permits = self.store.list("permits")
        known_zones = {doc["zone"] for doc in self.store.list("activities") if doc.get("zone")}
        known_zones |= {doc["zone"] for doc in permits if doc.get("zone")}
        zone = next((z for z in sorted(known_zones) if z.upper() == request.zone.strip().upper()), None)
        if zone is None:
            raise CommitError(
                400,
                "INVALID_REQUEST",
                f"Zone {request.zone} is not a zone of the yard.",
                [f"zone: must be one of {', '.join(sorted(known_zones))}"],
            )
        numbers = [int(m.group(1)) for doc in permits if (m := _PERMIT_ID.match(str(doc.get("permitId", ""))))]
        permit_id = f"PTW-{max(numbers, default=FIRST_PERMIT_NUMBER - 1) + 1:04d}"
        permit = Permit(
            id=permit_id,
            permit_id=permit_id,
            permit_type=request.permit_type,
            zone=zone,
            valid_from=request.valid_from,
            valid_to=request.valid_to,
            status="ACTIVE",
            issued_by=principal.name,
        )
        doc = permit.dump()
        if request.run_id:
            doc["runId"] = request.run_id
        self.store.upsert("permits", doc)
        log.info("Permit %s issued for %s by %s", permit_id, zone, principal.name)
        return permit

    def health(self) -> dict[str, str]:
        return {"status": "ok", "store": "local" if self.settings.local_data else "cosmos", "ledger": self.ledger.kind}


def build_ledger(settings: Settings) -> Ledger:
    if settings.local_data:
        return SqliteLedger(settings.ledger_db_path)
    return SqlLedger(settings.sql_server, settings.sql_database)


def build_service(settings: Settings | None = None) -> CommitService:
    """Local JSON state + SQLite ledger for ``DATA_BACKEND=local``; Cosmos DB + Azure SQL for ``azure``."""
    settings = settings or get_settings()
    return CommitService(get_store(settings=settings), build_ledger(settings), settings)
