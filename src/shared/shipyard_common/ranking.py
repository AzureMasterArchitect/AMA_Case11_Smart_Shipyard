"""Option ranking (FR-09): days recovered, added cost and dock adherence."""

from __future__ import annotations

from .contracts import SolverOption

STRATEGY_ORDER = {"resequence_overtime": 0, "dock_swap": 1, "absorb": 2}
STRATEGY_TITLES = {
    "resequence_overtime": "Resequence + targeted overtime",
    "dock_swap": "Dock swap + in-dock ER outfitting",
    "absorb": "Absorb: zero-cost resequence",
}


def score_usd(option: SolverOption, late_day_cost_usd: int, dock_disruption_penalty_usd: int) -> int:
    """score = daysRecovered x lateDayCost - addedCost - dockBookingsChanged x dockDisruptionPenalty."""
    if not option.feasible:
        return -(10**15)
    return (
        (option.days_recovered or 0) * late_day_cost_usd
        - (option.added_cost_usd or 0)
        - (option.dock_bookings_changed or 0) * dock_disruption_penalty_usd
    )


def rank_options(
    options: list[SolverOption], late_day_cost_usd: int, dock_disruption_penalty_usd: int
) -> list[tuple[int, int, SolverOption]]:
    """Returns ``(rank, score, option)`` sorted by rank (1 = best).

    Ties: higher score, then more days recovered, then lower added cost, then strategy order.
    Infeasible options rank last.
    """
    scored = [(score_usd(o, late_day_cost_usd, dock_disruption_penalty_usd), o) for o in options]
    scored.sort(
        key=lambda so: (
            not so[1].feasible,
            -so[0],
            -(so[1].days_recovered or 0),
            so[1].added_cost_usd or 0,
            STRATEGY_ORDER[so[1].strategy],
        )
    )
    return [(i + 1, s, o) for i, (s, o) in enumerate(scored)]
