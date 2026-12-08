"""Design-change impact derivation (L4, runs only inside the client enclave - FR-02, SEC-05).

The agent reads a change order and its synthetic design extracts and turns the
changed quantities into activity duration deltas:
``delta = ceil(sum(quantity) / productivityPerDay)``, per activity.
Only the resulting :class:`ImpactDelta` leaves the enclave.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from .contracts import ImpactDelta, ImpactItem


def derive_delta(
    change_order: dict[str, Any], extracts: list[dict[str, Any]], work_type_map: dict[str, Any]
) -> ImpactDelta:
    quantities: dict[str, float] = defaultdict(float)
    dock_need: dict[str, str] = {}
    for extract in sorted(extracts, key=lambda e: e["extractId"]):
        if extract["changeOrderId"] != change_order["changeOrderId"]:
            raise ValueError(f"Extract {extract['extractId']} does not belong to {change_order['changeOrderId']}")
        for change in extract["changes"]:
            mapping = work_type_map[change["workType"]]
            if change["unit"] != mapping["unit"]:
                raise ValueError(f"Unit mismatch for {change['workType']}: {change['unit']} != {mapping['unit']}")
            quantities[mapping["activityId"]] += float(change["quantity"])
            dock_need[mapping["activityId"]] = mapping["dockNeed"]
    rates = {m["activityId"]: float(m["productivityPerDay"]) for m in work_type_map.values()}
    items = [
        ImpactItem(
            activity_id=activity_id,
            duration_delta_days=math.ceil(round(quantities[activity_id] / rates[activity_id], 6)),
            dock_need=dock_need[activity_id],
        )
        for activity_id in sorted(quantities)
    ]
    return ImpactDelta(change_order_id=change_order["changeOrderId"], hull_id=change_order["hullId"], items=items)
