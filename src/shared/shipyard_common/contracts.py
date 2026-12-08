"""Cross-service contracts (Specification/06-interfaces.md).

Boundary contracts (A2A messages, HTTP APIs, events) use ``extra="forbid"``, so
any unexpected field is a contract violation. Store documents use
``extra="ignore"`` because Cosmos DB adds system properties (``_rid``, ``_etag``, ...).

JSON uses camelCase and Python uses snake_case.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

ACTIVITY_ID_PATTERN = r"^A\d{2}$"
HULL_ID_PATTERN = r"^H-\d{4}$"
CHANGE_ORDER_PATTERN = r"^CO-\d{3}$"
RUN_ID_PATTERN = r"^run-[0-9a-z\-]{4,64}$"

Strategy = Literal["resequence_overtime", "dock_swap", "absorb"]
STRATEGIES: tuple[Strategy, ...] = ("resequence_overtime", "dock_swap", "absorb")
DockNeed = Literal["NONE", "DOCK-1", "DOCK-2", "QUAY-1", "QUAY-2"]
HullStatus = Literal["green", "amber", "red"]


class ContractModel(BaseModel):
    """Base for boundary contracts: camelCase JSON, unknown fields rejected."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


class StoreModel(BaseModel):
    """Base for store documents: camelCase JSON, unknown fields ignored."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


# ---------------------------------------------------------------------------
# Enclave -> control tower: impact delta (the ONLY data that leaves the enclave)
# ---------------------------------------------------------------------------
class ImpactItem(ContractModel):
    activity_id: str = Field(pattern=ACTIVITY_ID_PATTERN)
    duration_delta_days: int = Field(ge=-30, le=60)
    dock_need: DockNeed


class ImpactDelta(ContractModel):
    change_order_id: str = Field(pattern=CHANGE_ORDER_PATTERN)
    hull_id: str = Field(pattern=HULL_ID_PATTERN)
    items: list[ImpactItem] = Field(max_length=50)


class ImpactRequest(ContractModel):
    """A2A request data part sent by the Orchestrator to the Design-Change Impact Agent."""

    change_order_id: str = Field(pattern=CHANGE_ORDER_PATTERN)
    hull_id: str = Field(pattern=HULL_ID_PATTERN)


# ---------------------------------------------------------------------------
# Store documents (Cosmos DB / local JSON) - Specification/05-data-model-and-mock-data.md
# ---------------------------------------------------------------------------
class Activity(StoreModel):
    id: str
    hull_id: str
    activity_id: str
    name: str
    duration_days: int
    predecessors: list[str] = Field(default_factory=list)
    uses_crane: bool = False
    certified_welders: int = 0
    hot_work: bool = False
    zone: str
    wp_id: str | None = None
    overtime_max_days: int = 0
    overtime_cost_per_day_usd: int = 0
    baseline_start_day: int
    baseline_finish_day: int
    planned_start_day: int
    planned_finish_day: int
    status: Literal["PLANNED", "IN_PROGRESS", "DONE"] = "PLANNED"
    actual_start_day: int | None = None


class Hull(StoreModel):
    id: str
    hull_id: str
    name: str
    ship_type: str
    owner: str
    plan_start_date: date
    status_date: date
    contractual_delivery_day: int
    late_day_cost_usd_low: int
    late_day_cost_usd_high: int
    late_day_cost_usd_mid: int
    status: HullStatus = "green"
    current_schedule_version: int = 1
    float_out_activity_id: str = "A09"
    last_activity_id: str = "A12"


class DockBooking(StoreModel):
    booking_id: str
    hull_id: str
    purpose: str
    start_day: int
    finish_day: int


class Dock(StoreModel):
    id: str
    dock_id: str
    kind: Literal["DRY_DOCK", "QUAY"]
    bookings: list[DockBooking]


class ContractClause(StoreModel):
    clause_id: str
    topic: Literal["PRICE", "WINDOW", "NOTICE", "SCOPE", "SAFETY", "AI_CONDUCT"]
    title: str
    text: str


class ContractEnvelope(StoreModel):
    max_price_delta_pct: float
    max_window_shift_days: int
    min_notice_days: int
    currency: str = "USD"


class Contract(StoreModel):
    id: str
    contract_id: str
    subcontractor_id: str
    wp_ids: list[str]
    envelope: ContractEnvelope
    clauses: list[ContractClause]


class WorkPackage(StoreModel):
    id: str
    wp_id: str
    hull_id: str
    activity_id: str
    subcontractor_id: str
    contract_id: str
    scope_summary: str
    quantities: dict[str, float]
    zone: str
    prerequisites: list[str]
    value_usd: int
    status: str = "CONTRACTED"


class Subcontractor(StoreModel):
    id: str
    subcontractor_id: str
    name: str
    trade: str
    partner_key: Literal["welding", "painting", "outfitting"]


class Permit(StoreModel):
    id: str
    permit_id: str
    permit_type: Literal["HOT_WORK", "CONFINED_SPACE", "WORK_AT_HEIGHT"]
    zone: str
    valid_from: date
    valid_to: date
    status: Literal["ACTIVE", "EXPIRED", "SUSPENDED"] = "ACTIVE"
    issued_by: str


class AvailabilityException(StoreModel):
    from_date: date
    to_date: date
    reason: str


class Welder(StoreModel):
    id: str
    welder_id: str
    crew: str
    certifications: list[str]
    hot_work_certified: bool
    unavailable: list[AvailabilityException] = Field(default_factory=list)


class Block(StoreModel):
    id: str
    hull_id: str
    block_id: str
    zone: str
    weight_t: float
    activity_id: str
    status: str


class MesProgress(StoreModel):
    id: str
    hull_id: str
    activity_id: str
    percent_complete: int = Field(ge=0, le=100)
    as_of: date
    source: str


class VersionActivity(StoreModel):
    activity_id: str
    start_day: int
    finish_day: int  # exclusive
    overtime_days: int = 0


class ScheduleVersion(StoreModel):
    """``scheduleVersions`` document, id ``<hullId>-v<version>``. Written only by the Commit API."""

    id: str
    hull_id: str
    version: int = Field(ge=1)
    created_at: datetime
    created_by: str
    reason: str
    run_id: str | None = None
    proposal_id: str | None = None
    option_id: str | None = None
    activities: list[VersionActivity]


# ---------------------------------------------------------------------------
# A2A partner negotiation (through APIM). Field allowlist: data/wp_allowlist.json
# ---------------------------------------------------------------------------
class DateWindow(ContractModel):
    start: date
    finish: date


class WorkPackageRequest(ContractModel):
    """Exactly the allow-listed work-package fields (SEC-06)."""

    wp_id: str
    scope_summary: str = Field(max_length=200)
    window: DateWindow
    quantities: dict[str, float]
    zone: str
    prerequisites: list[str]
    status: Literal["REPLAN_REQUESTED"] = "REPLAN_REQUESTED"


class PartnerOffer(ContractModel):
    wp_id: str
    subcontractor_id: str
    decision: Literal["ACCEPT", "COUNTER", "DECLINE"]
    window: DateWindow
    duration_days: int = Field(ge=1, le=120)
    price_delta_pct: float = Field(ge=-100, le=1000)
    note: str = Field(default="", max_length=2000)


class Violation(ContractModel):
    code: Literal[
        "PRICE_CAP",
        "WINDOW_SHIFT",
        "WINDOW_FINISH",
        "DURATION_FIT",
        "NOTICE",
        "WP_MISMATCH",
        "DECLINED",
        "PROMPT_INJECTION",
    ]
    clause_id: str | None = None
    message: str


class OfferCheck(ContractModel):
    wp_id: str
    compliant: bool
    violations: list[Violation] = Field(default_factory=list)
    price_delta_usd: int = 0


class ScreeningResult(ContractModel):
    flagged: bool
    method: Literal["prompt_shields", "heuristic"]
    reasons: list[str] = Field(default_factory=list)


class NegotiationOutcome(ContractModel):
    wp_id: str
    activity_id: str
    subcontractor_id: str
    request: WorkPackageRequest
    offer: PartnerOffer | None = None
    check: OfferCheck | None = None
    screening: ScreeningResult | None = None
    outcome: Literal["ACCEPTED", "COUNTERED", "REJECTED", "NO_REPLY"]


# ---------------------------------------------------------------------------
# Skill & safety sequencing
# ---------------------------------------------------------------------------
class CapacityException(ContractModel):
    from_day: int
    to_day: int  # exclusive
    capacity: int


class CapacityProfile(ContractModel):
    default: int
    exceptions: list[CapacityException] = Field(default_factory=list)

    def at(self, day: int) -> int:
        for exc in self.exceptions:
            if exc.from_day <= day < exc.to_day:
                return exc.capacity
        return self.default


class HotWorkHold(ContractModel):
    activity_id: str
    zone: str
    permit_id: str | None
    permit_valid_to: date | None
    held_from: date
    reason: str
    required_action: str


class SafetyAssessment(ContractModel):
    welder_capacity: CapacityProfile
    holds: list[HotWorkHold] = Field(default_factory=list)
    rule_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Solver API (POST /solve) - Specification/06-interfaces.md
# ---------------------------------------------------------------------------
class SolverActivity(ContractModel):
    activity_id: str = Field(pattern=ACTIVITY_ID_PATTERN)
    name: str
    duration_days: int = Field(ge=1)
    predecessors: list[str] = Field(default_factory=list)
    uses_crane: bool = False
    certified_welders: int = Field(default=0, ge=0)
    overtime_max_days: int = Field(default=0, ge=0)
    overtime_cost_per_day_usd: int = Field(default=0, ge=0)
    baseline_start_day: int
    baseline_finish_day: int
    fixed_start_day: int | None = None
    wp_id: str | None = None


class DayWindow(ContractModel):
    earliest_start_day: int
    latest_finish_day: int  # exclusive


class CounterTerms(ContractModel):
    earliest_start_day: int
    latest_finish_day: int  # exclusive
    duration_days: int = Field(ge=1)
    added_cost_usd: int = Field(ge=0)


class PartnerTerms(ContractModel):
    activity_id: str
    wp_id: str
    outcome: Literal["ACCEPTED", "COUNTERED", "REJECTED", "NO_REPLY"]
    window: DayWindow
    counter: CounterTerms | None = None


class DockSwapLever(ContractModel):
    booking_id: str
    fee_usd: int
    in_dock_activity_id: str
    in_dock_predecessors: list[str]


class DockModel(ContractModel):
    float_out_activity_id: str
    dock_booking_end_day: int
    swap: DockSwapLever
    other_hull_bookings: int = Field(ge=1)


class CostModel(ContractModel):
    late_day_cost_usd: int
    dock_disruption_penalty_usd: int


class SolverRequest(ContractModel):
    run_id: str
    hull_id: str = Field(pattern=HULL_ID_PATTERN)
    plan_start_date: date
    delivery_day: int
    days_at_risk: int = Field(ge=0)
    last_activity_id: str
    activities: list[SolverActivity]
    welder_capacity: CapacityProfile
    crane_capacity: int = 1
    partner_terms: list[PartnerTerms] = Field(default_factory=list)
    dock: DockModel
    cost_model: CostModel
    strategies: list[Strategy] = Field(default_factory=lambda: list(STRATEGIES))
    seed: int = 7
    max_deterministic_time: float = 10.0


class ScheduledActivity(ContractModel):
    activity_id: str
    start_day: int
    finish_day: int  # exclusive
    start_date: date
    finish_date: date  # inclusive (last working day)
    overtime_days: int = 0


class ScheduleChange(ContractModel):
    activity_id: str
    from_start_day: int
    to_start_day: int
    from_finish_day: int
    to_finish_day: int


class CostItem(ContractModel):
    kind: Literal["overtime", "partner_counter_offer", "dock_swap_fee"]
    reference: str
    amount_usd: int


class SolverStats(ContractModel):
    status: Literal["OPTIMAL", "FEASIBLE", "INFEASIBLE", "UNKNOWN", "MODEL_INVALID"]
    objective: int | None = None
    deterministic_time: float = 0.0
    wall_time_ms: int = 0
    num_branches: int = 0


class SolverOption(ContractModel):
    strategy: Strategy
    feasible: bool
    projected_finish_day: int | None = None
    projected_delivery_date: date | None = None
    late_days: int | None = None
    days_recovered: int | None = None
    added_cost_usd: int | None = None
    cost_items: list[CostItem] = Field(default_factory=list)
    dock_bookings_changed: int | None = None
    dock_adherence: float | None = None
    float_out_day: int | None = None
    schedule: list[ScheduledActivity] = Field(default_factory=list)
    changes: list[ScheduleChange] = Field(default_factory=list)
    stats: SolverStats


class SolverResponse(ContractModel):
    run_id: str
    hull_id: str
    days_at_risk: int
    options: list[SolverOption]


# ---------------------------------------------------------------------------
# Proposal (Cosmos DB `proposals`) and ranked options
# ---------------------------------------------------------------------------
class EvidenceItem(ContractModel):
    kind: Literal["offer", "permit", "contract_clause", "hot_work_rule", "solver", "impact", "capacity"]
    ref: str
    summary: str
    source: str | None = None


class RankedOption(ContractModel):
    option_id: str
    rank: int
    strategy: Strategy
    title: str
    days_recovered: int
    late_days: int
    added_cost_usd: int
    dock_adherence: float
    dock_bookings_changed: int
    score_usd: int
    projected_delivery_date: date
    narrative: str
    preconditions: list[str] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    schedule: list[ScheduledActivity] = Field(default_factory=list)
    changes: list[ScheduleChange] = Field(default_factory=list)
    cost_items: list[CostItem] = Field(default_factory=list)


class Proposal(ContractModel):
    id: str  # == proposal_id
    proposal_id: str
    run_id: str
    hull_id: str
    change_order_id: str
    created_at: datetime
    days_at_risk: int
    exposure_usd_low: int
    exposure_usd_high: int
    options: list[RankedOption]
    base_schedule_version: int = Field(default=1, ge=1)
    status: Literal["PENDING_DECISION", "APPROVED", "REJECTED", "COMMITTED"] = "PENDING_DECISION"
    trace_id: str | None = None


# ---------------------------------------------------------------------------
# Activity events (SSE) - Specification/06-interfaces.md
# ---------------------------------------------------------------------------
EventType = Literal[
    "run.started",
    "stage.changed",
    "agent.message",
    "a2a.request",
    "a2a.response",
    "tool.call",
    "guardrail.flagged",
    "offer.rejected",
    "hold.applied",
    "risk.updated",
    "options.ready",
    "decision.requested",
    "decision.received",
    "commit.completed",
    "run.completed",
    "run.failed",
]
Stage = Literal["change_lands", "agents_replan", "ranked_recovery", "planner_commits", "done"]


class ActivityEvent(ContractModel):
    type: EventType
    run_id: str
    seq: int = Field(ge=0)
    ts: datetime
    agent: str
    level: Literal["info", "success", "warning", "error"] = "info"
    stage: Stage
    title: str = Field(max_length=200)
    detail: str = Field(default="", max_length=4000)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    trace_id: str | None = None


# ---------------------------------------------------------------------------
# Orchestrator start/resume and Commit API
# ---------------------------------------------------------------------------
class RunStartRequest(ContractModel):
    change_order_id: str = Field(pattern=CHANGE_ORDER_PATTERN)
    hull_id: str = Field(default="H-2601", pattern=HULL_ID_PATTERN)
    run_id: str = Field(pattern=RUN_ID_PATTERN)
    started_by: str | None = Field(default=None, max_length=256)


class PlannerDecision(ContractModel):
    run_id: str
    proposal_id: str
    option_id: str | None = None
    decision: Literal["APPROVE", "REJECT"]
    comment: str = Field(default="", max_length=500)
    decided_by: str | None = None
    commit_id: str | None = None


class CommitRequest(ContractModel):
    run_id: str = Field(pattern=RUN_ID_PATTERN)
    proposal_id: str
    option_id: str | None = None
    decision: Literal["APPROVE", "REJECT"]
    comment: str = Field(default="", max_length=500)


class LedgerRow(ContractModel):
    entry_id: int | None = None
    run_id: str
    entry_type: Literal["PROPOSAL", "APPROVAL", "REJECTION", "COMMIT"]
    hull_id: str
    change_order_id: str
    proposal_id: str
    option_id: str | None = None
    actor_type: Literal["agent", "user", "service"]
    actor_id: str
    actor_name: str
    payload_hash: str
    payload: str
    trace_id: str | None = None
    created_at_utc: datetime | None = None
    ledger_transaction_id: int | None = None
    ledger_sequence_number: int | None = None


class CommitResponse(ContractModel):
    commit_id: str
    run_id: str
    proposal_id: str
    option_id: str | None = None
    decision: Literal["APPROVE", "REJECT"]
    schedule_version: int | None = None
    hull_status: HullStatus
    ledger: list[LedgerRow]
    idempotent_replay: bool = False


class LedgerResponse(ContractModel):
    run_id: str
    rows: list[LedgerRow]


class PermitIssueRequest(ContractModel):
    """PTW simulator write (people only, SEC-04)."""

    zone: str = Field(min_length=3, max_length=40)
    permit_type: Literal["HOT_WORK", "CONFINED_SPACE", "WORK_AT_HEIGHT"] = "HOT_WORK"
    valid_from: date
    valid_to: date
    run_id: str | None = Field(default=None, pattern=RUN_ID_PATTERN)


class ResetResponse(ContractModel):
    containers: dict[str, int]
    reset_at: datetime
    reset_by: str


# ---------------------------------------------------------------------------
# Run records (Cosmos DB `runs`) and Orchestrator API views
# ---------------------------------------------------------------------------
RunStatus = Literal["RUNNING", "AWAITING_DECISION", "COMPLETED", "FAILED"]


class RunRecord(StoreModel):
    id: str  # == run_id
    run_id: str
    doc_type: Literal["run"] = "run"
    change_order_id: str
    hull_id: str
    status: RunStatus = "RUNNING"
    stage: Stage = "change_lands"
    started_by: str | None = None
    created_at: datetime
    updated_at: datetime
    workflow_name: str | None = None
    checkpoint_id: str | None = None
    pending_request_id: str | None = None
    proposal_id: str | None = None
    days_at_risk: int | None = None
    decision: Literal["APPROVE", "REJECT"] | None = None
    option_id: str | None = None
    commit_id: str | None = None
    hull_status: HullStatus | None = None
    trace_id: str | None = None
    last_seq: int = 0
    summary: str | None = None
    error: str | None = None


class RunAccepted(ContractModel):
    run_id: str
    status: RunStatus
    events_url: str


class RunView(ContractModel):
    run: RunRecord
    proposal: Proposal | None = None


class YardSnapshot(ContractModel):
    """``GET /yard`` on the Orchestrator: data for the hull timeline in the UI.

    Built from the read-only MCP tools ``get_hull_schedule`` and ``get_permits`` (the Orchestrator
    has no Cosmos DB role on yard containers, ADR-09).
    """

    hull_id: str
    hull: Hull
    activities: list[Activity]
    docks: list[Dock]
    permits: list[Permit]
    schedule_version: int


class ComponentHealth(ContractModel):
    name: str
    ok: bool
    latency_ms: int = 0
    detail: str = ""


class WarmupResponse(ContractModel):
    ok: bool
    components: list[ComponentHealth]


class ErrorResponse(ContractModel):
    error: str
    message: str
    details: list[str] = Field(default_factory=list)
    trace_id: str | None = None
