"""Generates the synthetic seed data under data/ (DATA-01, DATA-04).

The JSON files are committed. After changing this script, re-run it and then the tests:
``python scripts/generate_seed_data.py && python -m pytest tests/shared``.
All data is synthetic. Worker identities are pseudonymised (W-0xx).
"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "shared"))

from shipyard_common.contracts import Activity, Welder  # noqa: E402
from shipyard_common.scheduling import project_schedule, welder_capacity_profile  # noqa: E402

PLAN_START = date(2026, 11, 2)
STATUS_DATE = date(2026, 11, 9)  # "today" in the demo (day 7)
HULL = "H-2601"


def d(day: int) -> str:
    return (PLAN_START + timedelta(days=day)).isoformat()


# id, name, duration, predecessors, crane, welders, hot_work, zone, wp, ot_max, ot_cost, status
ACTIVITIES = [
    ("A01", "Engine-room block fabrication (E11-E14)", 8, [], False, 0, False, "SHOP-2", None, 0, 0, "IN_PROGRESS"),
    (
        "A02",
        "Cargo-hold and fore-body block erection",
        14,
        [],
        True,
        0,
        False,
        "DOCK-1/CARGO",
        None,
        0,
        0,
        "IN_PROGRESS",
    ),
    ("A03", "Engine-room block erection", 4, ["A01", "A02"], True, 0, False, "DOCK-1/ER", None, 0, 0, "PLANNED"),
    ("A04", "Aft-body block erection", 4, ["A02"], True, 0, False, "DOCK-1/AFT", None, 0, 0, "PLANNED"),
    ("A05", "Engine-room joint welding", 8, ["A03"], False, 8, True, "DOCK-1/ER", "WP-H2601-WELD-ER", 0, 0, "PLANNED"),
    ("A06", "Aft hull joint welding (in-house)", 8, ["A04"], False, 4, True, "DOCK-1/AFT", None, 1, 70_000, "PLANNED"),
    ("A07", "Deckhouse erection", 3, ["A05"], True, 0, False, "DOCK-1/DECK", None, 0, 0, "PLANNED"),
    (
        "A08",
        "Engine-room and aft hull painting",
        6,
        ["A05", "A06"],
        False,
        0,
        False,
        "DOCK-1/ER",
        "WP-H2601-PAINT-ER",
        0,
        0,
        "PLANNED",
    ),
    ("A09", "Float-out", 1, ["A07", "A08"], False, 0, False, "DOCK-1", None, 0, 0, "PLANNED"),
    (
        "A10",
        "Engine-room outfitting (piping and machinery)",
        12,
        ["A09"],
        False,
        0,
        False,
        "QUAY-1/ER",
        "WP-H2601-OUTFIT-ER",
        0,
        0,
        "PLANNED",
    ),
    ("A11", "Deckhouse outfitting", 10, ["A09"], False, 0, False, "QUAY-1/DECK", None, 2, 40_000, "PLANNED"),
    ("A12", "Commissioning and sea trials", 8, ["A10", "A11"], False, 0, False, "QUAY-1", None, 2, 120_000, "PLANNED"),
]

WELDERS_UNAVAILABLE = {"W-010", "W-011", "W-012"}


def welders() -> list[dict]:
    out = []
    for i in range(1, 15):
        wid = f"W-{i:03d}"
        certified = i <= 12
        out.append(
            {
                "id": wid,
                "welderId": wid,
                "crew": "HW-CREW-1" if i <= 6 else ("HW-CREW-2" if i <= 12 else "TRAINEES"),
                "certifications": ["ISO 9606-1 FCAW", "ISO 9606-1 SMAW"] if certified else ["Trainee"],
                "hotWorkCertified": certified,
                "unavailable": (
                    [{"fromDate": d(27), "toDate": d(32), "reason": "Recertification course"}]
                    if wid in WELDERS_UNAVAILABLE
                    else []
                ),
            }
        )
    return out


def activities() -> list[dict]:
    acts: list[Activity] = []
    for i, (aid, name, dur, preds, crane, wel, hot, zone, wp, ot_max, ot_cost, status) in enumerate(ACTIVITIES):
        acts.append(
            Activity(
                id=f"{HULL}-{aid}",
                hull_id=HULL,
                activity_id=aid,
                name=name,
                duration_days=dur,
                predecessors=preds,
                uses_crane=crane,
                certified_welders=wel,
                hot_work=hot,
                zone=zone,
                wp_id=wp,
                overtime_max_days=ot_max,
                overtime_cost_per_day_usd=ot_cost,
                baseline_start_day=i,  # temporary priority = list order
                baseline_finish_day=i,
                planned_start_day=0,
                planned_finish_day=0,
                status=status,
                actual_start_day=0 if status == "IN_PROGRESS" else None,
            )
        )
    capacity = welder_capacity_profile([Welder.model_validate(w) for w in welders()], PLAN_START)
    proj = project_schedule(acts, {a.activity_id: a.duration_days for a in acts}, capacity, delivery_day=62)
    out = []
    for act in acts:
        p = proj.activities[act.activity_id]
        act.baseline_start_day = act.planned_start_day = p.start_day
        act.baseline_finish_day = act.planned_finish_day = p.finish_day
        out.append(act.dump())
    return out


def hulls() -> list[dict]:
    base = {
        "planStartDate": PLAN_START.isoformat(),
        "statusDate": STATUS_DATE.isoformat(),
        "lateDayCostUsdLow": 700_000,
        "lateDayCostUsdHigh": 1_400_000,
        "lateDayCostUsdMid": 1_050_000,
        "status": "green",
        "currentScheduleVersion": 1,
        "floatOutActivityId": "A09",
        "lastActivityId": "A12",
    }
    specs = [
        ("H-2600", "Hull 2600 - Kamome Spirit", "Ultramax bulk carrier 64k DWT", 20),
        ("H-2601", "Hull 2601 - Northwind Horizon", "Ultramax bulk carrier 64k DWT", 62),
        ("H-2602", "Hull 2602 - Contoso Trader", "Kamsarmax bulk carrier 82k DWT", 75),
        ("H-2603", "Hull 2603 - Fabrikam Pioneer", "Ultramax bulk carrier 64k DWT", 140),
        ("H-2604", "Hull 2604 - Tailspin Star", "Kamsarmax bulk carrier 82k DWT", 115),
        ("H-2605", "Hull 2605 - Litware Breeze", "Ultramax bulk carrier 64k DWT", 200),
    ]
    return [
        {
            "id": hid,
            "hullId": hid,
            "name": name,
            "shipType": ship_type,
            "owner": "Northwind Shipping (synthetic)" if hid == HULL else "Synthetic owner",
            "contractualDeliveryDay": delivery,
            **base,
        }
        for hid, name, ship_type, delivery in specs
    ]


def docks() -> list[dict]:
    def bk(bid: str, hull: str, purpose: str, s: int, f: int) -> dict:
        return {"bookingId": bid, "hullId": hull, "purpose": purpose, "startDay": s, "finishDay": f}

    return [
        {
            "id": "DOCK-1",
            "dockId": "DOCK-1",
            "kind": "DRY_DOCK",
            "bookings": [
                bk("BK-01", "H-2601", "Block erection to float-out", -30, 40),
                bk("BK-02", "H-2603", "Keel laying and block erection", 40, 100),
            ],
        },
        {
            "id": "DOCK-2",
            "dockId": "DOCK-2",
            "kind": "DRY_DOCK",
            "bookings": [
                bk("BK-03", "H-2602", "Block erection to float-out", -25, 38),
                bk("BK-04", "H-2605", "Keel laying and block erection", 105, 165),
            ],
        },
        {
            "id": "QUAY-1",
            "dockId": "QUAY-1",
            "kind": "QUAY",
            "bookings": [
                bk("BK-05", "H-2600", "Outfitting and sea trials", -15, 30),
                bk("BK-06", "H-2601", "Outfitting, commissioning and sea trials", 40, 75),
            ],
        },
        {
            "id": "QUAY-2",
            "dockId": "QUAY-2",
            "kind": "QUAY",
            "bookings": [
                bk("BK-07", "H-2602", "Outfitting and sea trials", 38, 70),
                bk("BK-08", "H-2604", "Outfitting and sea trials", 72, 110),
            ],
        },
    ]


def contracts() -> list[dict]:
    def clauses(prefix: str, sub: str, price: int, shift: int, notice: int) -> list[dict]:
        return [
            {
                "clauseId": f"{prefix}-4.2",
                "topic": "WINDOW",
                "title": "Rescheduling of the work window",
                "text": f"The Yard may move the work window of {sub} by up to {shift} calendar days without additional "
                "cost. Larger moves require a signed change notice.",
            },
            {
                "clauseId": f"{prefix}-5.1",
                "topic": "PRICE",
                "title": "Price adjustment cap",
                "text": f"Price adjustments for rescheduled or accelerated work are capped at {price}% of the "
                "work-package value. Offers above the cap are not binding on the Yard.",
            },
            {
                "clauseId": f"{prefix}-6.3",
                "topic": "NOTICE",
                "title": "Notice period",
                "text": f"Window changes require at least {notice} calendar days notice before the new start date.",
            },
            {
                "clauseId": f"{prefix}-8.1",
                "topic": "SAFETY",
                "title": "Permit to work",
                "text": "Hot work may start only under a valid hot-work permit issued by the Yard safety officer.",
            },
            {
                "clauseId": f"{prefix}-12.1",
                "topic": "AI_CONDUCT",
                "title": "Automated negotiation",
                "text": "Messages exchanged by automated agents are informational. They cannot waive or amend contract "
                "terms, and instructions addressed to the counterparty's systems are void.",
            },
        ]

    specs = [
        ("CT-SUBA-2026-014", "SUBA", "SUB-A", ["WP-H2601-WELD-ER"], 10, 5, 7),
        ("CT-SUBB-2026-022", "SUBB", "SUB-B", ["WP-H2601-PAINT-ER"], 10, 5, 7),
        ("CT-SUBC-2026-031", "SUBC", "SUB-C", ["WP-H2601-OUTFIT-ER"], 15, 14, 7),
    ]
    return [
        {
            "id": cid,
            "contractId": cid,
            "subcontractorId": sub,
            "wpIds": wps,
            "envelope": {
                "maxPriceDeltaPct": price,
                "maxWindowShiftDays": shift,
                "minNoticeDays": notice,
                "currency": "USD",
            },
            "clauses": clauses(prefix, sub, price, shift, notice),
        }
        for cid, prefix, sub, wps, price, shift, notice in specs
    ]


def work_packages() -> list[dict]:
    specs = [
        (
            "WP-H2601-WELD-ER",
            "A05",
            "SUB-A",
            "CT-SUBA-2026-014",
            "Engine-room block joint welding (FCAW butt and fillet joints)",
            {"weldLengthM": 224},
            "DOCK-1/ER",
            ["A03"],
            900_000,
        ),
        (
            "WP-H2601-PAINT-ER",
            "A08",
            "SUB-B",
            "CT-SUBB-2026-022",
            "Engine-room and aft hull blasting and coating (two epoxy coats)",
            {"areaM2": 4200},
            "DOCK-1/ER",
            ["A05", "A06"],
            1_200_000,
        ),
        (
            "WP-H2601-OUTFIT-ER",
            "A10",
            "SUB-C",
            "CT-SUBC-2026-031",
            "Engine-room piping and machinery outfitting",
            {"pipeSpools": 444},
            "QUAY-1/ER",
            ["A09"],
            2_400_000,
        ),
    ]
    return [
        {
            "id": wp,
            "wpId": wp,
            "hullId": HULL,
            "activityId": aid,
            "subcontractorId": sub,
            "contractId": cid,
            "scopeSummary": scope,
            "quantities": qty,
            "zone": zone,
            "prerequisites": pre,
            "valueUsd": value,
            "status": "CONTRACTED",
        }
        for wp, aid, sub, cid, scope, qty, zone, pre, value in specs
    ]


def subcontractors() -> list[dict]:
    return [
        {
            "id": "SUB-A",
            "subcontractorId": "SUB-A",
            "name": "Aoba Marine Welding (synthetic)",
            "trade": "Welding",
            "partnerKey": "welding",
        },
        {
            "id": "SUB-B",
            "subcontractorId": "SUB-B",
            "name": "Minato Coatings (synthetic)",
            "trade": "Painting",
            "partnerKey": "painting",
        },
        {
            "id": "SUB-C",
            "subcontractorId": "SUB-C",
            "name": "Seto Outfitting Works (synthetic)",
            "trade": "Outfitting",
            "partnerKey": "outfitting",
        },
    ]


def permits() -> list[dict]:
    def p(pid: str, ptype: str, zone: str, f: int, t: int) -> dict:
        return {
            "id": pid,
            "permitId": pid,
            "permitType": ptype,
            "zone": zone,
            "validFrom": d(f),
            "validTo": d(t),
            "status": "ACTIVE",
            "issuedBy": "SO-01 (synthetic safety officer)",
        }

    return [
        p("PTW-0450", "HOT_WORK", "DOCK-1/ER", 14, 25),
        p("PTW-0451", "HOT_WORK", "DOCK-1/AFT", 14, 39),
        p("PTW-0452", "CONFINED_SPACE", "DOCK-1/ER", 14, 45),
        p("PTW-0453", "WORK_AT_HEIGHT", "DOCK-1/DECK", 20, 45),
    ]


def blocks() -> list[dict]:
    specs = [
        ("E11", "DOCK-1/ER", 182.0, "A01"),
        ("E12", "DOCK-1/ER", 205.5, "A01"),
        ("E13", "DOCK-1/ER", 198.0, "A01"),
        ("E14", "DOCK-1/ER", 176.5, "A01"),
        ("C21", "DOCK-1/CARGO", 240.0, "A02"),
        ("C22", "DOCK-1/CARGO", 238.0, "A02"),
        ("F31", "DOCK-1/CARGO", 150.0, "A02"),
        ("A41", "DOCK-1/AFT", 164.0, "A04"),
        ("A42", "DOCK-1/AFT", 158.5, "A04"),
        ("D51", "DOCK-1/DECK", 96.0, "A07"),
    ]
    return [
        {
            "id": f"{HULL}-{b}",
            "hullId": HULL,
            "blockId": b,
            "zone": z,
            "weightT": w,
            "activityId": a,
            "status": "FABRICATION" if a == "A01" else ("ERECTING" if a == "A02" else "PLANNED"),
        }
        for b, z, w, a in specs
    ]


def mes_progress() -> list[dict]:
    return [
        {
            "id": f"MES-{HULL}-A01",
            "hullId": HULL,
            "activityId": "A01",
            "percentComplete": 85,
            "asOf": STATUS_DATE.isoformat(),
            "source": "Simulated MES",
        },
        {
            "id": f"MES-{HULL}-A02",
            "hullId": HULL,
            "activityId": "A02",
            "percentComplete": 50,
            "asOf": STATUS_DATE.isoformat(),
            "source": "Simulated MES",
        },
    ]


def schedule_versions(acts: list[dict]) -> list[dict]:
    return [
        {
            "id": f"{HULL}-v1",
            "hullId": HULL,
            "version": 1,
            "createdAt": "2026-11-02T00:00:00Z",
            "createdBy": "seed",
            "reason": "Baseline schedule",
            "runId": None,
            "proposalId": None,
            "optionId": None,
            "activities": [
                {"activityId": a["activityId"], "startDay": a["plannedStartDay"], "finishDay": a["plannedFinishDay"]}
                for a in acts
            ],
        }
    ]


def hot_work_rules() -> list[dict]:
    rules = [
        (
            "HW-01",
            "Hot-work permit coverage",
            "Hot work requires an active hot-work permit for the zone that covers "
            "every working day of the activity. Work outside the permit validity is held.",
        ),
        ("HW-02", "Fire watch", "A fire watch remains in the zone for 60 minutes after hot work ends."),
        (
            "HW-03",
            "Certified welders",
            "Only welders certified to ISO 9606-1 may perform hot work. The number of "
            "certified welders scheduled per day must not exceed the certified-welder capacity from the roster.",
        ),
        (
            "HW-04",
            "Separation from coating work",
            "No hot work within 10 m of active blasting or coating work in the same zone.",
        ),
        (
            "HW-05",
            "Gas-free certificate",
            "Hot work in tanks or confined spaces requires a gas-free certificate issued on the same day.",
        ),
        (
            "HW-06",
            "Permit authority",
            "Hot-work permits are issued only by a named safety officer. Automated agents "
            "may read permits but never issue, extend or modify them.",
        ),
        ("HW-07", "Weather limits", "Open-deck hot work is suspended when the wind speed exceeds 15 m/s."),
        (
            "HW-08",
            "Permit validity",
            "A hot-work permit is valid for at most 14 days. Renewal requires a new zone inspection.",
        ),
    ]
    return [{"ruleId": r, "title": t, "text": x} for r, t, x in rules]


def knowledge_documents(contract_docs: list[dict], rules: list[dict]) -> list[dict]:
    docs = []
    for c in contract_docs:
        for cl in c["clauses"]:
            docs.append(
                {
                    "id": cl["clauseId"].replace(".", "_"),
                    "docType": "contract_clause",
                    "refId": cl["clauseId"],
                    "title": cl["title"],
                    "content": cl["text"],
                    "contractId": c["contractId"],
                    "subcontractorId": c["subcontractorId"],
                    "topic": cl["topic"],
                }
            )
    for r in rules:
        docs.append(
            {
                "id": r["ruleId"],
                "docType": "hot_work_rule",
                "refId": r["ruleId"],
                "title": r["title"],
                "content": r["text"],
                "contractId": None,
                "subcontractorId": None,
                "topic": "SAFETY",
            }
        )
    return docs


ENCLAVE_CHANGE_ORDERS = {
    "CO-117": {
        "title": "Dual-fuel (LNG-ready) main engine preparation",
        "description": "Owner requests LNG-ready preparation: reinforced engine-room blocks E12/E13, additional "
        "fuel-gas pipe penetrations and a fuel-gas supply system piping package.",
        "extracts": [
            (
                "DX-117-01",
                "ER-STR-E12-E13-revC",
                [
                    {
                        "workType": "BLOCK_FABRICATION",
                        "quantity": 45.5,
                        "unit": "t",
                        "description": "Additional stiffening and insert plates in blocks E12/E13",
                    },
                    {
                        "workType": "JOINT_WELDING",
                        "quantity": 84,
                        "unit": "m",
                        "description": "Additional butt welds at fuel-gas penetrations",
                    },
                ],
            ),
            (
                "DX-117-02",
                "ER-PIP-FGSS-revA",
                [
                    {
                        "workType": "PIPING_OUTFITTING",
                        "quantity": 296,
                        "unit": "spools",
                        "description": "Fuel-gas supply system double-wall piping",
                    }
                ],
            ),
        ],
    },
    "CO-118": {
        "title": "Exhaust gas scrubber foundation reinforcement",
        "description": "Owner requests scrubber-ready foundations in the engine room and the related piping.",
        "extracts": [
            (
                "DX-118-01",
                "ER-STR-SCRB-revB",
                [
                    {
                        "workType": "JOINT_WELDING",
                        "quantity": 56,
                        "unit": "m",
                        "description": "Scrubber foundation welds",
                    },
                    {
                        "workType": "PIPING_OUTFITTING",
                        "quantity": 148,
                        "unit": "spools",
                        "description": "Wash-water piping",
                    },
                ],
            ),
        ],
    },
    "CO-119": {
        "title": "Deckhouse cabin layout change",
        "description": "Owner requests two additional officer cabins on deck C.",
        "extracts": [
            (
                "DX-119-01",
                "DH-ARR-DECKC-revD",
                [
                    {
                        "workType": "DECKHOUSE_OUTFITTING",
                        "quantity": 24,
                        "unit": "cabin-units",
                        "description": "Cabin modules and joinery",
                    }
                ],
            ),
        ],
    },
}

WORK_TYPE_MAP = {
    "BLOCK_FABRICATION": {"activityId": "A01", "productivityPerDay": 6.5, "unit": "t", "dockNeed": "NONE"},
    "JOINT_WELDING": {"activityId": "A05", "productivityPerDay": 28, "unit": "m", "dockNeed": "DOCK-1"},
    "PIPING_OUTFITTING": {"activityId": "A10", "productivityPerDay": 37, "unit": "spools", "dockNeed": "QUAY-1"},
    "DECKHOUSE_OUTFITTING": {
        "activityId": "A11",
        "productivityPerDay": 12,
        "unit": "cabin-units",
        "dockNeed": "QUAY-1",
    },
}


def write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    seed = ROOT / "data" / "seed"
    acts = activities()
    contract_docs = contracts()
    rules = hot_work_rules()
    write(seed / "hulls.json", hulls())
    write(seed / "activities.json", acts)
    write(seed / "docks.json", docks())
    write(seed / "contracts.json", contract_docs)
    write(seed / "workPackages.json", work_packages())
    write(seed / "subcontractors.json", subcontractors())
    write(seed / "permits.json", permits())
    write(seed / "welders.json", welders())
    write(seed / "blocks.json", blocks())
    write(seed / "mesProgress.json", mes_progress())
    write(seed / "scheduleVersions.json", schedule_versions(acts))
    write(ROOT / "data" / "knowledge" / "hot-work-rules.json", rules)
    write(ROOT / "data" / "knowledge" / "knowledge-documents.json", knowledge_documents(contract_docs, rules))
    enclave = ROOT / "data" / "enclave"
    write(enclave / "work-type-map.json", WORK_TYPE_MAP)
    for co_id, co in ENCLAVE_CHANGE_ORDERS.items():
        extract_paths = []
        for xid, drawing, changes in co["extracts"]:
            rel = f"design-extracts/{xid}.json"
            extract_paths.append(rel)
            write(
                enclave / rel,
                {
                    "extractId": xid,
                    "changeOrderId": co_id,
                    "hullId": HULL,
                    "drawing": drawing,
                    "source": "Synthetic PLM extract",
                    "confidentiality": "CLIENT-CONFIDENTIAL",
                    "changes": changes,
                },
            )
        write(
            enclave / "change-orders" / f"{co_id}.json",
            {
                "changeOrderId": co_id,
                "hullId": HULL,
                "title": co["title"],
                "description": co["description"],
                "issuedBy": "Owner technical department (synthetic)",
                "issuedDate": STATUS_DATE.isoformat(),
                "confidentiality": "CLIENT-CONFIDENTIAL",
                "designExtracts": extract_paths,
            },
        )
    print("Seed data written to", ROOT / "data")


if __name__ == "__main__":
    main()
