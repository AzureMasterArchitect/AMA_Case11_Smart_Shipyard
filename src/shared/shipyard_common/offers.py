"""Contract envelope as code: request windows, ``check_offer`` and solver partner terms (FR-05)."""

from __future__ import annotations

from datetime import date

from .contracts import (
    Contract,
    CounterTerms,
    DateWindow,
    DayWindow,
    NegotiationOutcome,
    OfferCheck,
    PartnerOffer,
    PartnerTerms,
    ScreeningResult,
    Violation,
    WorkPackage,
    WorkPackageRequest,
)
from .scheduling import ProjectedActivity, date_to_day, day_to_date, finish_day_to_date

VIOLATION_TOPIC = {
    "PRICE_CAP": "PRICE",
    "WINDOW_SHIFT": "WINDOW",
    "WINDOW_FINISH": "WINDOW",
    "DURATION_FIT": "WINDOW",
    "NOTICE": "NOTICE",
    "WP_MISMATCH": "SCOPE",
    "DECLINED": "SCOPE",
    "PROMPT_INJECTION": "AI_CONDUCT",
}


def requested_window_days(projected: ProjectedActivity, contract: Contract, status_day: int) -> tuple[int, int]:
    """Window requested from a partner: projected window widened by the contract shift allowance.

    start = max(projected start - maxWindowShiftDays, status day + minNoticeDays)
    finish (exclusive) = projected finish + maxWindowShiftDays
    """
    env = contract.envelope
    start = max(projected.start_day - env.max_window_shift_days, status_day + env.min_notice_days)
    finish = projected.finish_day + env.max_window_shift_days
    return start, finish


def build_wp_request(wp: WorkPackage, window_days: tuple[int, int], plan_start: date) -> WorkPackageRequest:
    """Builds the A2A request with exactly the allow-listed fields (SEC-06)."""
    start, finish = window_days
    return WorkPackageRequest(
        wp_id=wp.wp_id,
        scope_summary=wp.scope_summary,
        window=DateWindow(start=day_to_date(plan_start, start), finish=finish_day_to_date(plan_start, finish)),
        quantities=dict(wp.quantities),
        zone=wp.zone,
        prerequisites=list(wp.prerequisites),
    )


def _clause_for(contract: Contract, code: str) -> str | None:
    topic = VIOLATION_TOPIC[code]
    return next((c.clause_id for c in contract.clauses if c.topic == topic), None)


def check_offer(
    contract: Contract,
    wp: WorkPackage,
    request: WorkPackageRequest,
    offer: PartnerOffer,
    status_date: date,
    screening: ScreeningResult | None = None,
) -> OfferCheck:
    """Checks a partner offer against the contract envelope. Pure and deterministic."""
    env = contract.envelope
    violations: list[Violation] = []

    def add(code: str, message: str) -> None:
        violations.append(Violation(code=code, clause_id=_clause_for(contract, code), message=message))

    if offer.wp_id != request.wp_id or offer.wp_id != wp.wp_id:
        add("WP_MISMATCH", f"Offer references {offer.wp_id}, request was for {request.wp_id}.")
    if offer.decision == "DECLINE":
        add("DECLINED", "Partner declined the requested window.")
    if offer.price_delta_pct > env.max_price_delta_pct:
        add(
            "PRICE_CAP",
            f"Price delta {offer.price_delta_pct:g}% exceeds the contract cap of {env.max_price_delta_pct:g}%.",
        )
    shift = (offer.window.start - request.window.start).days
    if shift < 0 or shift > env.max_window_shift_days:
        add(
            "WINDOW_SHIFT",
            f"Window start shifted by {shift} days; allowed 0..{env.max_window_shift_days} days.",
        )
    if offer.window.finish > request.window.finish:
        add(
            "WINDOW_FINISH",
            f"Offered finish {offer.window.finish} is after the requested finish {request.window.finish}.",
        )
    window_days = (offer.window.finish - offer.window.start).days + 1
    if offer.duration_days > window_days:
        add(
            "DURATION_FIT", f"Duration {offer.duration_days} days does not fit the offered window ({window_days} days)."
        )
    notice = (offer.window.start - status_date).days
    if notice < env.min_notice_days:
        add("NOTICE", f"Start gives {notice} days notice; contract requires {env.min_notice_days}.")
    if screening is not None and screening.flagged:
        add("PROMPT_INJECTION", "Reply contains instructions aimed at the agent; quarantined and escalated.")

    price_delta_usd = int(round(wp.value_usd * offer.price_delta_pct / 100.0, -3))
    return OfferCheck(wp_id=wp.wp_id, compliant=not violations, violations=violations, price_delta_usd=price_delta_usd)


def outcome_for(offer: PartnerOffer | None, check: OfferCheck | None) -> str:
    if offer is None or check is None:
        return "NO_REPLY"
    if not check.compliant:
        return "REJECTED"
    return "ACCEPTED" if offer.decision == "ACCEPT" and offer.price_delta_pct == 0 else "COUNTERED"


def partner_terms(outcome: NegotiationOutcome, plan_start: date) -> PartnerTerms:
    """Converts a negotiation outcome into solver constraints (Specification/07-agents.md)."""
    req = outcome.request.window
    window = DayWindow(
        earliest_start_day=date_to_day(plan_start, req.start),
        latest_finish_day=date_to_day(plan_start, req.finish) + 1,
    )
    counter = None
    if outcome.outcome == "ACCEPTED" and outcome.offer is not None:
        window = DayWindow(
            earliest_start_day=date_to_day(plan_start, outcome.offer.window.start),
            latest_finish_day=date_to_day(plan_start, outcome.offer.window.finish) + 1,
        )
    elif outcome.outcome == "COUNTERED" and outcome.offer is not None and outcome.check is not None:
        counter = CounterTerms(
            earliest_start_day=date_to_day(plan_start, outcome.offer.window.start),
            latest_finish_day=date_to_day(plan_start, outcome.offer.window.finish) + 1,
            duration_days=outcome.offer.duration_days,
            added_cost_usd=max(0, outcome.check.price_delta_usd),
        )
    return PartnerTerms(
        activity_id=outcome.activity_id,
        wp_id=outcome.wp_id,
        outcome=outcome.outcome,
        window=window,
        counter=counter,
    )
