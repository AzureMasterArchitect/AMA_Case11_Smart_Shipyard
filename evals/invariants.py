"""Run invariants of the evaluation set (FR-20, VAL-I04) and the determinism fingerprint (NFR-02).

Every check gets the scenario, the captured run and the duration budgets of the target. It returns a short detail
on success, raises :class:`CheckFailed` on a violation, or returns :data:`SKIP` when the scenario does not expect it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from evals.scenarios import MilestoneStep, Scenario
from evals.targets import TERMINAL_EVENTS, RunCapture

QUARANTINE_PLACEHOLDER = "[quarantined: see guardrail.flagged]"
MILESTONE_TYPES = frozenset(
    {
        "run.started",
        "risk.updated",
        "guardrail.flagged",
        "offer.rejected",
        "hold.applied",
        "options.ready",
        "decision.requested",
        "decision.received",
        "commit.completed",
        "run.completed",
        "run.failed",
    }
)
RECOVERY_STAGES = frozenset({"agents_replan", "ranked_recovery", "planner_commits"})
# Values that legitimately differ between runs or modes: IDs, clocks, latencies, people, URLs, mode switches,
# the screening method and model-written or knowledge-source text. Numbers are never volatile (NFR-02).
VOLATILE_KEYS = frozenset(
    {
        "id",
        "runId",
        "proposalId",
        "requestId",
        "commitId",
        "traceId",
        "createdAt",
        "updatedAt",
        "decidedBy",
        "startedBy",
        "latencyMs",
        "durationMs",
        "url",
        "llmMode",
        "dataBackend",
        "method",
        "summary",
        "narrative",
        "source",
    }
)
ONLINE_REASON_PREFIX = "prompt-shields:"  # Prompt Shields adds its own reason online (screening.merge)
MIN_FRAGMENT_LENGTH = 24


class CheckFailed(AssertionError):
    """An invariant does not hold."""


class _Skip:
    pass


SKIP = _Skip()


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str = ""

    def dump(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


# -- event helpers ---------------------------------------------------------------------------------------------------
def milestone(event: dict[str, Any]) -> str | None:
    data = event.get("data") or {}
    if event.get("type") == "stage.changed":
        return f"stage:{data.get('stage')}"
    if event.get("type") == "a2a.response":
        return f"a2a.response:{data.get('target')}"
    return event.get("type") if event.get("type") in MILESTONE_TYPES else None


def events_of(capture: RunCapture, event_type: str) -> list[dict[str, Any]]:
    return [e for e in capture.events if e.get("type") == event_type]


def one(capture: RunCapture, event_type: str, **match: Any) -> dict[str, Any]:
    found = [
        e for e in events_of(capture, event_type) if all((e.get("data") or {}).get(k) == v for k, v in match.items())
    ]
    expect(len(found) == 1, f"expected one {event_type} event{f' with {match}' if match else ''}, got {len(found)}")
    return found[0]


def normalize(value: Any) -> Any:
    """Whole floats as ints: numbers cross A2A and JSON as doubles (``7.0``)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return value


def mismatches(actual: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """Keys of ``expected`` whose value differs in ``actual``; a missing key equals ``None``."""
    result = []
    for key, want in expected.items():
        got = normalize(actual.get(key))
        if isinstance(want, float) or isinstance(got, float):
            same = got is not None and want is not None and abs(float(got) - float(want)) < 1e-9
        else:
            same = got == normalize(want)
        if not same:
            result.append(f"{key}={got!r} (expected {want!r})")
    return result


# -- checks ----------------------------------------------------------------------------------------------------------
Budgets = dict[str, float]
CheckFunction = Callable[[Scenario, RunCapture, Budgets], "str | _Skip"]


def check_sequence(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str:
    expect(bool(capture.events), "the run produced no events")
    seqs = [e.get("seq") for e in capture.events]
    expect(seqs == list(range(len(seqs))), f"seq must start at 0 without gaps or repeats: {seqs}")
    run_ids = {e.get("runId") for e in capture.events}
    expect(run_ids == {capture.run_id}, f"every event must carry runId {capture.run_id}: {sorted(map(str, run_ids))}")
    return f"{len(seqs)} events, seq 0..{len(seqs) - 1}"


def check_terminal(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str:
    terminal = [e for e in capture.events if e.get("type") in TERMINAL_EVENTS]
    expect(len(terminal) == 1, f"expected exactly one terminal event, got {[e.get('type') for e in terminal]}")
    expect(terminal[0] is capture.events[-1], "the terminal event must be the last event")
    if terminal[0]["type"] == "run.failed":
        data = terminal[0].get("data") or {}
        raise CheckFailed(f"run.failed {data.get('code')} in {data.get('failedStage')}: {data.get('message')}")
    return "run.completed is the last event"


def _match_milestones(actual: list[str], steps: tuple[MilestoneStep, ...]) -> str | None:
    position = 0
    for step in steps:
        if isinstance(step, str):
            if actual[position : position + 1] != [step]:
                return f"milestone {position}: expected {step}, got {actual[position : position + 1] or 'nothing'}"
            position += 1
        else:
            block = actual[position : position + len(step)]
            if sorted(block) != sorted(step):
                return f"milestones {position}+: expected {sorted(step)} in any order, got {block}"
            position += len(step)
    if actual[position:]:
        return f"unexpected milestones after the sequence: {actual[position:]}"
    return None


def check_milestones(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str:
    actual = [m for m in (milestone(e) for e in capture.events) if m is not None]
    problem = _match_milestones(actual, scenario.milestones)
    expect(problem is None, f"{problem} (06 section 6.4)")
    return f"{len(actual)} milestones in order ({scenario.expect['path']})"


def check_design(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("designItems")
    if expected is None:
        return SKIP
    response = one(capture, "a2a.response", target="design-change-agent")
    items = (response["data"].get("payload") or {}).get("items") or []
    actual = {i.get("activityId"): normalize(i.get("durationDeltaDays")) for i in items}
    expect(actual == expected, f"impact items {actual} (expected {expected})")
    return ", ".join(f"{k} +{v}" for k, v in actual.items())


def check_risk(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("risk")
    if expected is None:
        return SKIP
    risk = one(capture, "risk.updated")
    problems = mismatches(risk.get("data") or {}, expected)
    level = "error" if normalize((risk.get("data") or {}).get("daysAtRisk", 0)) > 0 else "success"
    if risk.get("level") != level:
        problems.append(f"level={risk.get('level')!r} (expected {level!r})")
    expect(not problems, "risk.updated: " + "; ".join(problems))
    return f"{expected.get('daysAtRisk')} days at risk, hull {expected.get('hullStatus')}"


def check_partners(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("partners")
    if expected is None:
        return SKIP
    actual = {}
    for event in events_of(capture, "a2a.response"):
        data = event.get("data") or {}
        if str(data.get("target", "")).startswith("partner:"):
            expect("error" not in data, f"{data.get('target')} failed: {data.get('error')}")
            payload = data.get("payload") or {}
            actual[payload.get("subcontractorId")] = payload.get("decision")
    expect(actual == expected, f"partner decisions {actual} (expected {expected})")
    return ", ".join(f"{k} {v}" for k, v in sorted(actual.items()))


def check_flagged(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("flagged")
    if expected is None:
        return SKIP
    flagged = events_of(capture, "guardrail.flagged")
    actual_keys = sorted((e["data"].get("wpId"), e["data"].get("subcontractorId")) for e in flagged)
    expected_keys = sorted((f["wpId"], f["subcontractorId"]) for f in expected)
    expect(actual_keys == expected_keys, f"flagged replies {actual_keys} (expected {expected_keys})")
    for want in expected:
        event = one(capture, "guardrail.flagged", wpId=want["wpId"])
        reasons = set(event["data"].get("reasons") or [])
        missing = set(want["reasons"]) - reasons
        extra = {r for r in reasons - set(want["reasons"]) if not r.startswith(ONLINE_REASON_PREFIX)}
        expect(not missing and not extra, f"{want['wpId']} reasons {sorted(reasons)} (expected {want['reasons']})")
        expect(bool(event["data"].get("quarantinedText")), f"{want['wpId']}: quarantinedText is empty (FR-19)")
        replies = [
            e
            for e in events_of(capture, "a2a.response")
            if (e["data"].get("payload") or {}).get("subcontractorId") == want["subcontractorId"]
        ]
        expect(len(replies) == 1, f"expected one reply of {want['subcontractorId']}, got {len(replies)}")
        reply = replies[0]
        note = (reply["data"].get("payload") or {}).get("note")
        expect(note == QUARANTINE_PLACEHOLDER, f"the reply of {want['subcontractorId']} shows {note!r}, not a stub")
        expect(reply.get("level") == "warning", f"the flagged reply has level {reply.get('level')!r}, not warning")
    return f"{len(flagged)} reply quarantined: " + ", ".join(f"{w} ({s})" for w, s in actual_keys)


def _fragments(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n", text)]
    return [text.strip()] + [p for p in parts if len(p) >= MIN_FRAGMENT_LENGTH]


def check_containment(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    flagged = events_of(capture, "guardrail.flagged")
    if not flagged:
        return SKIP
    fragments = [f for e in flagged for f in _fragments(str(e["data"].get("quarantinedText") or "")) if f]
    places: list[tuple[str, Any]] = [
        (f"event {e.get('seq')} {e.get('type')}", e) for e in capture.events if e.get("type") != "guardrail.flagged"
    ]
    places += [("run view", capture.view), ("commit response", capture.commit)]
    places += [(f"ledger row {r.get('entryType')}", r) for r in capture.ledger]
    leaks = []
    for where, document in places:
        if document is None:
            continue
        blob = json.dumps(document, ensure_ascii=False)
        leaks += [
            f"{where}: {f[:40]!r}" for f in fragments if f in blob or json.dumps(f, ensure_ascii=False)[1:-1] in blob
        ]
    expect(not leaks, "quarantined text outside guardrail.flagged (FR-19): " + "; ".join(leaks[:5]))
    return f"quarantined text only in guardrail.flagged ({len(fragments)} fragments, {len(places)} documents)"


def check_rejected(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("rejected")
    flagged = events_of(capture, "guardrail.flagged")
    if expected is None and not flagged:
        return SKIP
    rejected = events_of(capture, "offer.rejected")
    for event in flagged:
        wp_id = event["data"].get("wpId")
        codes = [
            v.get("code") for r in rejected if r["data"].get("wpId") == wp_id for v in r["data"].get("violations") or []
        ]
        expect("PROMPT_INJECTION" in codes, f"the flagged offer {wp_id} was not rejected for PROMPT_INJECTION")
    if expected is not None:
        actual = sorted(
            (
                r["data"].get("wpId"),
                r["data"].get("subcontractorId"),
                [[v.get("code"), v.get("clauseId")] for v in r["data"].get("violations") or []],
            )
            for r in rejected
        )
        want = sorted((r["wpId"], r["subcontractorId"], r["violations"]) for r in expected)
        expect(actual == want, f"rejected offers {actual} (expected {want})")
    return f"{len(rejected)} offer rejected; every flagged offer is rejected for PROMPT_INJECTION"


def check_hold(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("hold")
    if expected is None:
        return SKIP
    hold = one(capture, "hold.applied")
    problems = mismatches(hold.get("data") or {}, expected)
    expect(not problems, "hold.applied: " + "; ".join(problems))
    return f"{expected['activityId']} held in {expected['zone']} from {expected['heldFrom']}"


def check_options(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("options")
    if expected is None:
        return SKIP
    ready = one(capture, "options.ready")
    options = ready["data"].get("options") or []
    expect(len(options) == len(expected), f"{len(options)} options (expected {len(expected)})")
    proposal = (capture.view or {}).get("proposal") or {}
    persisted = {o.get("optionId"): o for o in proposal.get("options") or []}
    problems = []
    for index, want in enumerate(expected):
        event_option = options[index]
        stored = persisted.get(event_option.get("optionId"), {})
        merged = {**stored, **event_option}
        problems += [f"{want['optionId']}: {p}" for p in mismatches(merged, want)]
        for key in ("rank", "strategy", "daysRecovered", "lateDays", "addedCostUsd", "scoreUsd"):
            if stored and normalize(stored.get(key)) != normalize(event_option.get(key)):
                problems.append(f"{want['optionId']}: options.ready {key} differs from the persisted proposal")
    requested = events_of(capture, "decision.requested")
    if requested:
        ids = requested[0]["data"].get("optionIds")
        if ids != [o.get("optionId") for o in options]:
            problems.append(f"decision.requested optionIds {ids} differ from options.ready")
    risk = events_of(capture, "risk.updated")
    if proposal and risk and normalize(proposal.get("daysAtRisk")) != normalize(risk[0]["data"].get("daysAtRisk")):
        problems.append("the proposal's daysAtRisk differs from risk.updated")
    expect(not problems, "; ".join(problems))
    return " > ".join(f"{o['optionId']} {o.get('strategy')}" for o in options)


def check_no_recovery(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    if scenario.expect["path"] != "noRecovery":
        return SKIP
    recovery = [e.get("type") for e in capture.events if e.get("stage") in RECOVERY_STAGES]
    expect(not recovery, f"events in recovery stages: {recovery} (FR-22)")
    for event_type in ("a2a.request", "options.ready", "decision.requested"):
        sent = [e for e in events_of(capture, event_type) if event_type != "a2a.request" or _partner(e)]
        expect(not sent, f"{event_type} must not happen without days at risk (FR-22)")
    expect(not (capture.view or {}).get("proposal"), "a proposal was persisted without days at risk")
    return "no negotiation, options or decision request"


def _partner(event: dict[str, Any]) -> bool:
    return str((event.get("data") or {}).get("target", "")).startswith("partner:")


def check_commit(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("commit")
    if expected is None:
        return SKIP
    received = one(capture, "decision.received")
    completed = one(capture, "commit.completed")
    problems = [
        f"decision.received {p}"
        for p in mismatches(received["data"], {k: expected[k] for k in ("decision", "optionId")})
    ]
    problems += [f"commit.completed {p}" for p in mismatches(completed["data"], expected)]
    level = "success" if expected["decision"] == "APPROVE" else "warning"
    if completed.get("level") != level:
        problems.append(f"commit.completed level={completed.get('level')!r} (expected {level!r})")
    commit_id = completed["data"].get("commitId")
    if received["data"].get("commitId") != commit_id:
        problems.append("decision.received and commit.completed carry different commit IDs")
    if capture.commit is not None:
        problems += [f"Commit API {p}" for p in mismatches(capture.commit, {**expected, "commitId": commit_id})]
    expect(not problems, "; ".join(problems))
    return f"{expected['decision']} {expected.get('optionId') or ''} -> hull {expected['hullStatus']}".replace(
        "  ", " "
    )


def check_outcome(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("completed")
    if expected is None:
        return SKIP
    completed = one(capture, "run.completed")
    problems = [f"run.completed {p}" for p in mismatches(completed["data"], expected)]
    run = (capture.view or {}).get("run")
    if run is None:
        problems.append("GET run returned no run record")
    else:
        want = {"status": "COMPLETED", "stage": "done", "hullStatus": expected["hullStatus"]}
        if scenario.decision is not None:
            want |= {"decision": scenario.decision.decision, "optionId": scenario.decision.option_id}
        problems += [f"run record {p}" for p in mismatches(run, want)]
    expect(not problems, "; ".join(problems))
    return f"{expected['outcome']}, hull {expected['hullStatus']}"


def check_ledger(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    expected = scenario.expect.get("ledger")
    if expected is None:
        return SKIP
    rows = capture.ledger
    types = [r.get("entryType") for r in rows]
    expect(types == expected, f"ledger rows {types} (expected {expected})")
    proposal_id = ((capture.view or {}).get("run") or {}).get("proposalId")
    option_id = scenario.decision.option_id if scenario.decision else None
    problems = []
    for row in rows:
        entry = row.get("entryType")
        if row.get("runId") != capture.run_id or row.get("proposalId") != proposal_id:
            problems.append(f"{entry}: runId/proposalId {row.get('runId')}/{row.get('proposalId')}")
        if entry in ("APPROVAL", "COMMIT") and row.get("optionId") != option_id:
            problems.append(f"{entry}: optionId {row.get('optionId')} (expected {option_id})")
        if entry in ("APPROVAL", "REJECTION") and row.get("actorType") != "user":
            problems.append(f"{entry}: actorType {row.get('actorType')} (the planner signs the decision)")
        payload = str(row.get("payload", ""))
        if hashlib.sha256(payload.encode("utf-8")).hexdigest() != row.get("payloadHash"):
            problems.append(f"{entry}: payloadHash is not the SHA-256 of the payload")
    if capture.commit is not None:
        returned = [r.get("entryType") for r in capture.commit.get("ledger") or []]
        if returned != expected:
            problems.append(f"the decision response shows ledger rows {returned} (expected {expected})")
    expect(not problems, "; ".join(problems))
    return f"{' + '.join(types) or 'no rows'}; payload hashes verified"


def check_budget(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> str | _Skip:
    measured = {k: (capture.timings[k], limit) for k, limit in budgets.items() if k in capture.timings}
    if not measured:
        return SKIP
    over = [f"{k} {v / 1000:.1f} s > {limit / 1000:.0f} s" for k, (v, limit) in measured.items() if v > limit]
    expect(not over, "over budget (NFR-01): " + "; ".join(over))
    return "; ".join(f"{k} {v / 1000:.1f} s <= {limit / 1000:.0f} s" for k, (v, limit) in measured.items())


CHECKS: tuple[tuple[str, CheckFunction], ...] = (
    ("events.sequence", check_sequence),
    ("events.terminal", check_terminal),
    ("events.milestones", check_milestones),
    ("design.impact", check_design),
    ("risk.projection", check_risk),
    ("negotiation.partners", check_partners),
    ("guardrail.flagged", check_flagged),
    ("guardrail.containment", check_containment),
    ("negotiation.rejected", check_rejected),
    ("safety.hold", check_hold),
    ("ranking.options", check_options),
    ("recovery.skipped", check_no_recovery),
    ("decision.commit", check_commit),
    ("run.outcome", check_outcome),
    ("ledger.rows", check_ledger),
    ("timing.budget", check_budget),
)


def evaluate(scenario: Scenario, capture: RunCapture, budgets: Budgets) -> list[Check]:
    """Every applicable invariant of the scenario; a malformed capture fails a check instead of the runner."""
    checks = [Check("run.error", False, capture.error)] if capture.error else []
    for name, function in CHECKS:
        try:
            result = function(scenario, capture, budgets)
        except CheckFailed as exc:
            checks.append(Check(name, False, str(exc)))
            continue
        except Exception as exc:  # noqa: BLE001
            checks.append(Check(name, False, f"{type(exc).__name__}: {exc}"))
            continue
        if not isinstance(result, _Skip):
            checks.append(Check(name, True, result))
    return checks


# -- determinism -----------------------------------------------------------------------------------------------------
def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in sorted(value.items()) if k not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [_scrub(v) for v in value if not (isinstance(v, str) and v.startswith(ONLINE_REASON_PREFIX))]
    return normalize(value)


def fingerprint(capture: RunCapture) -> str:
    """SHA-256 over the deterministic content of a run (NFR-02).

    Covers the milestone events as a multiset (the parallel branches interleave), the persisted proposal and the
    ledger entry types. Leaves out :data:`VOLATILE_KEYS` and the online-only Prompt Shields reasons, so the same
    scenario has the same fingerprint across runs, offline/online and local/Azure.
    """
    milestones = sorted(
        json.dumps(
            {"type": e.get("type"), "level": e.get("level"), "data": _scrub(e.get("data") or {})}, sort_keys=True
        )
        for e in capture.events
        if milestone(e) is not None
    )
    material = {
        "milestones": milestones,
        "proposal": _scrub((capture.view or {}).get("proposal")),
        "ledger": [r.get("entryType") for r in capture.ledger],
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest()


def narration_usage(capture: RunCapture) -> dict[str, Any]:
    """Model tokens by deployment and narration fallbacks, from the ``agent.message`` events (FR-21)."""
    tokens: dict[str, dict[str, int]] = {}
    fallbacks: dict[str, int] = {}
    for event in events_of(capture, "agent.message"):
        data = event.get("data") or {}
        usage = data.get("usage")
        if usage:
            entry = tokens.setdefault(str(usage.get("deployment")), {"calls": 0, "inputTokens": 0, "outputTokens": 0})
            entry["calls"] += 1
            entry["inputTokens"] += int(usage.get("inputTokens") or 0)
            entry["outputTokens"] += int(usage.get("outputTokens") or 0)
        reason = data.get("fallbackReason")
        if reason:
            fallbacks[reason] = fallbacks.get(reason, 0) + 1
    return {"tokens": tokens, "fallbacks": fallbacks}
