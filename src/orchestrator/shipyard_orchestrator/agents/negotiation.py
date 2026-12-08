"""Subcontractor Negotiation Agent (FR-05, FR-06, FR-19): one A2A request per affected work package.

Specification/07-agents.md section 5. Replies are untrusted: they are validated against the contract,
screened for prompt injection, quarantined when flagged and checked against the contract envelope by the
``check_offer`` yard tool, so the envelope cannot be influenced by the agent or the partner.
"""

from __future__ import annotations

import asyncio
import time

from agent_framework import WorkflowContext, handler
from shipyard_common import offers, planning
from shipyard_common.contracts import (
    EvidenceItem,
    NegotiationOutcome,
    OfferCheck,
    PartnerOffer,
    WorkPackage,
)
from shipyard_common.planning import PlanningData
from shipyard_common.scheduling import Projection

from ..messages import NegotiationDone, RiskAssessed
from . import ServiceExecutor, usd

AGENT = "negotiation-agent"
IDENTITY = "negotiation"
QUARANTINED = "[quarantined: see guardrail.flagged]"


def _reason(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {text}"[:300] if text else type(exc).__name__


class Negotiation(ServiceExecutor):
    def __init__(self, services) -> None:  # type: ignore[no-untyped-def]
        super().__init__("negotiation", services)

    @handler
    async def run(self, msg: RiskAssessed, ctx: WorkflowContext[NegotiationDone]) -> None:
        data = msg.context.planning_data()
        projection = msg.projected()
        packages = planning.affected_work_packages(data, projection)
        outcomes = await asyncio.gather(*(self._negotiate(data, wp, projection) for wp in packages))
        await ctx.send_message(NegotiationDone(assessed=msg, outcomes=list(outcomes)))

    async def _negotiate(self, data: PlanningData, wp: WorkPackage, projection: Projection) -> NegotiationOutcome:
        s = self.services
        request = planning.negotiation_request(data, wp, projection)
        persona = data.subcontractors[wp.subcontractor_id].partner_key
        target = f"partner:{persona}"
        payload = request.dump()
        s.emit(
            "a2a.request",
            AGENT,
            f"A2A SendMessage to {wp.subcontractor_id} ({persona}) for {wp.wp_id}",
            f"Requested window {request.window.start}..{request.window.finish}; allow-listed fields only.",
            data={
                "target": target,
                "url": s.adapters.partners.url_for(persona),
                "method": "SendMessage",
                "payload": payload,
            },
        )
        started = time.perf_counter()

        def latency() -> int:
            return int((time.perf_counter() - started) * 1000)

        # 1. Contract: transport errors, timeouts and invalid replies become NO_REPLY.
        try:
            reply = await s.adapters.partners.send(persona, payload)
            offer = PartnerOffer.model_validate(reply)
        except Exception as exc:  # noqa: BLE001 - a partner failure never fails the run
            reason = _reason(exc)
            s.emit(
                "a2a.response",
                AGENT,
                f"No valid reply from {wp.subcontractor_id} for {wp.wp_id}: contract terms apply",
                reason,
                level="warning",
                data={"target": target, "latencyMs": latency(), "payload": {}, "error": reason},
            )
            return NegotiationOutcome(
                wp_id=wp.wp_id,
                activity_id=wp.activity_id,
                subcontractor_id=wp.subcontractor_id,
                request=request,
                outcome="NO_REPLY",
            )
        elapsed = latency()

        # 2. Screening of the untrusted note (Prompt Shields online + heuristic in every mode).
        screening, warning = await s.adapters.screener.screen(offer.note)
        if warning:
            s.message(AGENT, f"Prompt Shields unavailable for {wp.wp_id}", warning, level="warning")

        # 3. Quarantine: the raw text appears only in guardrail.flagged and is never used again.
        shown = offer.model_copy(update={"note": QUARANTINED}) if screening.flagged else offer
        s.emit(
            "a2a.response",
            AGENT,
            f"{wp.subcontractor_id} replied {offer.decision} for {wp.wp_id}",
            f"{offer.duration_days} d from {offer.window.start}, {offer.price_delta_pct:+g}%",
            level="warning" if screening.flagged else "info",
            data={"target": target, "latencyMs": elapsed, "payload": shown.dump()},
        )
        if screening.flagged:
            s.emit(
                "guardrail.flagged",
                AGENT,
                f"Prompt injection quarantined in the {wp.subcontractor_id} reply for {wp.wp_id}",
                f"Method {screening.method}; reasons: {', '.join(screening.reasons)}. "
                "The partner text is untrusted and is not used as instructions.",
                level="warning",
                data={
                    "wpId": wp.wp_id,
                    "subcontractorId": wp.subcontractor_id,
                    "method": screening.method,
                    "reasons": screening.reasons,
                    "quarantinedText": offer.note,
                },
            )

        # 4. Contract envelope as code (MCP check_offer with the negotiation identity).
        result = await s.tool(
            AGENT,
            IDENTITY,
            "check_offer",
            {"wpId": wp.wp_id, "request": payload, "offer": shown.dump(), "screening": screening.dump()},
        )
        check = OfferCheck.model_validate(result)

        # 5. Outcome.
        outcome = NegotiationOutcome(
            wp_id=wp.wp_id,
            activity_id=wp.activity_id,
            subcontractor_id=wp.subcontractor_id,
            request=request,
            offer=shown,
            check=check,
            screening=screening,
            outcome=offers.outcome_for(offer, check),  # type: ignore[arg-type]
        )
        if outcome.outcome == "REJECTED":
            codes = ", ".join(v.code for v in check.violations)
            s.emit(
                "offer.rejected",
                AGENT,
                f"{wp.subcontractor_id} offer for {wp.wp_id} rejected: {codes}",
                " ".join(v.message for v in check.violations) + " Contract terms apply.",
                level="warning",
                evidence=[
                    EvidenceItem(kind="contract_clause", ref=v.clause_id, summary=v.message, source="check_offer")
                    for v in check.violations
                    if v.clause_id
                ],
                data={
                    "wpId": wp.wp_id,
                    "subcontractorId": wp.subcontractor_id,
                    "violations": [v.dump() for v in check.violations],
                },
            )
        elif outcome.outcome == "COUNTERED":
            s.message(
                AGENT,
                f"{wp.subcontractor_id} counter-offer for {wp.wp_id}: {offer.duration_days} d from "
                f"{offer.window.start}, {offer.price_delta_pct:+g}% ({usd(check.price_delta_usd)}) — compliant",
                "The counter-offer is optional for the solver; the contract terms remain the hard window.",
                kind="negotiation",
            )
        else:
            s.message(
                AGENT,
                f"{wp.subcontractor_id} accepted {wp.wp_id}: {offer.duration_days} d from {offer.window.start} "
                "at the contract price — compliant",
                kind="negotiation",
                level="success",
            )
        return outcome
