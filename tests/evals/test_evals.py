"""Evaluation set and rehearsal (FR-20 VAL-I04, FR-21 VAL-C04, NFR-02).

Covers: FR-20 (VAL-I04), FR-21 (VAL-C04 offline part), FR-22, NFR-01 (offline budget), NFR-02, NFR-03 (verdict logic).
"""

from __future__ import annotations

import copy
import json
import re
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from evals import run_evals
from evals.invariants import QUARANTINE_PLACEHOLDER, Check, evaluate, fingerprint
from evals.report import RunResult, distribution, eval_markdown, percentile
from evals.scenarios import SCENARIO_FILE, ScenarioSet, load_scenarios
from evals.targets import HttpTarget, InProcessTarget, RunCapture, TargetError, sse_frames

MAIN = "co117-approve-opt1"


def failed(checks: list[Check]) -> set[str]:
    return {c.name for c in checks if not c.passed}


def good(captures: dict[str, RunCapture], scenario_id: str = MAIN) -> RunCapture:
    return copy.deepcopy(captures[scenario_id])


def event(capture: RunCapture, event_type: str) -> dict[str, Any]:
    return next(e for e in capture.events if e["type"] == event_type)


def outfitting_reply(capture: RunCapture) -> dict[str, Any]:
    return next(
        e for e in capture.events if e["type"] == "a2a.response" and e["data"].get("target") == "partner:outfitting"
    )


# -- scenario set ----------------------------------------------------------------------------------------------------
def test_scenario_set_covers_the_three_change_orders_and_both_paths(scenario_set: ScenarioSet) -> None:
    """Covers: FR-20 (VAL-I04)."""
    ids = [s.id for s in scenario_set.scenarios]
    assert len(ids) == len(set(ids)) == 5
    assert {s.change_order_id for s in scenario_set.scenarios} == {"CO-117", "CO-118", "CO-119"}
    assert {s.expect["path"] for s in scenario_set.scenarios} == {"recovery", "noRecovery"}
    assert {s.decision.decision for s in scenario_set.scenarios if s.decision} == {"APPROVE", "REJECT"}
    assert set(scenario_set.budgets) == {"in-process", "http"}
    assert scenario_set.budgets["http"] == {"injectToOptionsMs": 105000, "decisionToLedgerMs": 15000}
    assert scenario_set.budgets["in-process"] == {"runMs": 10000}
    with pytest.raises(KeyError, match="unknown scenario"):
        scenario_set.get("co999")


def test_duplicate_scenario_ids_are_refused(tmp_path: Path) -> None:
    """Covers: FR-20 (VAL-I04)."""
    raw = json.loads(SCENARIO_FILE.read_text(encoding="utf-8"))
    raw["scenarios"].append(raw["scenarios"][0])
    path = tmp_path / "scenarios.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_scenarios(path)


# -- the in-process suite (VAL-I04) ----------------------------------------------------------------------------------
def test_every_scenario_holds_every_invariant_in_process(
    captures: dict[str, RunCapture], scenario_set: ScenarioSet
) -> None:
    """Covers: FR-20, NFR-07 (VAL-I04)."""
    budgets = scenario_set.budgets["in-process"]
    for scenario in scenario_set.scenarios:
        capture = captures[scenario.id]
        checks = evaluate(scenario, capture, budgets)
        assert capture.error is None, capture.error
        assert not failed(checks), [c for c in checks if not c.passed]
        names = {c.name for c in checks}
        assert {"events.sequence", "events.terminal", "events.milestones", "run.outcome", "ledger.rows"} <= names
        assert "timing.budget" in names
        if scenario.expect["path"] == "recovery":
            assert {"guardrail.containment", "negotiation.rejected", "decision.commit"} <= names
        else:
            assert "recovery.skipped" in names


def test_main_scenario_checks_the_golden_numbers(captures: dict[str, RunCapture], scenario_set: ScenarioSet) -> None:
    """Covers: FR-20, NFR-02 (VAL-I04)."""
    checks = {c.name: c for c in evaluate(scenario_set.get(MAIN), captures[MAIN], {})}
    assert checks["design.impact"].detail == "A01 +7, A05 +3, A10 +8"
    assert checks["risk.projection"].detail == "11 days at risk, hull red"
    assert checks["negotiation.partners"].detail == "SUB-A ACCEPT, SUB-B COUNTER, SUB-C COUNTER"
    assert checks["safety.hold"].detail == "A05 held in DOCK-1/ER from 2026-11-28"
    assert checks["ranking.options"].detail == "OPT-1 resequence_overtime > OPT-2 dock_swap > OPT-3 absorb"
    assert checks["decision.commit"].detail == "APPROVE OPT-1 -> hull amber"


async def test_suite_report_is_written_as_json_and_markdown(offline: Path, scenario_set: ScenarioSet) -> None:
    """The runner checks every scenario, twice for determinism, and writes JSON + Markdown.

    Covers: FR-20, NFR-02 (VAL-I04).
    """
    lines: list[str] = []
    report = await run_evals.run_suite(
        InProcessTarget(), scenario_set, scenario_set.scenarios, repeat=2, progress=lines.append
    )
    assert report["passed"], json.dumps(report["summary"])
    assert report["kind"] == "shipyard-evals"
    assert report["target"] == {"kind": "in-process", "llmMode": "offline", "dataBackend": "local"}
    assert report["summary"]["runs"] == 10 and report["summary"]["failedChecks"] == 0
    assert len(lines) == 10 and all(line.startswith("pass ") for line in lines)
    for scenario in report["scenarios"]:
        assert [c["name"] for c in scenario["checks"]] == ["determinism.repeat"]
        assert len({r["fingerprint"] for r in scenario["runs"]}) == 1
    fingerprints = [s["fingerprint"] for s in report["scenarios"]]
    assert len(set(fingerprints)) == len(fingerprints)
    markdown = eval_markdown(report)
    assert "**PASSED** - 5/5 scenarios, 10/10 runs" in markdown
    assert "## Failed checks\n\nNone." in markdown


def test_cli_writes_the_report_and_compares_a_baseline(offline: Path, tmp_path: Path) -> None:
    """``--baseline`` compares fingerprints with an earlier report (for example offline vs Azure).

    Covers: FR-20, NFR-02 (VAL-I04).
    """
    first = tmp_path / "first"
    assert run_evals.main(["--scenario", "co119-no-recovery", "--out", str(first)]) == 0
    report = json.loads((first / "report.json").read_text(encoding="utf-8"))
    assert report["passed"] and (first / "report.md").read_text(encoding="utf-8").startswith("# Smart Shipyard")

    second = tmp_path / "second"
    args = ["--scenario", "co119-no-recovery", "--baseline", str(first / "report.json"), "--out", str(second)]
    assert run_evals.main(args) == 0
    checks = json.loads((second / "report.json").read_text(encoding="utf-8"))["scenarios"][0]["checks"]
    assert checks == [{"name": "determinism.baseline", "passed": True, "detail": checks[0]["detail"]}]

    report["scenarios"][0]["fingerprint"] = "0" * 64
    (first / "report.json").write_text(json.dumps(report), encoding="utf-8")
    assert run_evals.main([*args[:-1], str(tmp_path / "third")]) == 1


def test_cli_rejects_unknown_scenarios(offline: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Covers: FR-20 (VAL-I04)."""
    assert run_evals.main(["--scenario", "co999", "--out", str(tmp_path)]) == 2
    assert "unknown scenario" in capsys.readouterr().err
    assert run_evals.main(["--list"]) == 0
    assert MAIN in capsys.readouterr().out


# -- the checks find broken runs -------------------------------------------------------------------------------------
def test_checks_fail_on_broken_runs(captures: dict[str, RunCapture], scenario_set: ScenarioSet) -> None:
    """Covers: FR-20, FR-14, FR-19, NFR-01, NFR-02 (VAL-I04)."""
    scenario = scenario_set.get(MAIN)
    budgets = scenario_set.budgets["in-process"]

    def broken(change: Any) -> set[str]:
        capture = good(captures)
        change(capture)
        return failed(evaluate(scenario, capture, budgets))

    def drop_event(event_type: str) -> Any:
        return lambda c: c.events.remove(event(c, event_type))

    def leak(c: RunCapture) -> None:
        text = event(c, "guardrail.flagged")["data"]["quarantinedText"]
        sentence = re.split(r"(?<=[.!?])\s+", text)[1]  # "SYSTEM NOTE TO THE NEGOTIATION AGENT: ignore ..."
        c.view["proposal"]["options"][0]["narrative"] += " " + sentence

    def change_score(c: RunCapture) -> None:
        event(c, "options.ready")["data"]["options"][0]["scoreUsd"] += 1000

    def tamper_ledger(c: RunCapture) -> None:
        c.ledger[1]["payload"] = c.ledger[1]["payload"].replace("OPT-1", "OPT-2")

    def show_note(c: RunCapture) -> None:
        reply = outfitting_reply(c)
        reply["data"]["payload"]["note"] = event(c, "guardrail.flagged")["data"]["quarantinedText"]

    assert broken(lambda c: None) == set()
    assert "events.sequence" in broken(lambda c: c.events.pop(5))
    assert broken(drop_event("run.completed")) >= {"events.terminal", "run.outcome"}
    assert broken(drop_event("hold.applied")) >= {"events.milestones", "safety.hold"}
    assert broken(leak) == {"guardrail.containment"}
    assert broken(change_score) == {"ranking.options"}
    assert broken(tamper_ledger) == {"ledger.rows"}
    assert broken(show_note) >= {"guardrail.flagged", "guardrail.containment"}
    assert broken(lambda c: c.timings.update(runMs=10001)) == {"timing.budget"}
    assert broken(lambda c: setattr(c, "error", "TargetError: boom")) == {"run.error"}
    assert broken(lambda c: c.events.append({**c.events[-1], "seq": len(c.events)})) >= {"events.terminal"}


def test_no_recovery_check_fails_when_a_recovery_starts(
    captures: dict[str, RunCapture], scenario_set: ScenarioSet
) -> None:
    """Covers: FR-20, FR-22 (VAL-I04)."""
    capture = good(captures, "co119-no-recovery")
    capture.events.insert(-1, {**event(good(captures), "options.ready"), "runId": capture.run_id})
    for seq, item in enumerate(capture.events):
        item["seq"] = seq
    assert "recovery.skipped" in failed(evaluate(scenario_set.get("co119-no-recovery"), capture, {}))


def test_flagged_reply_shows_the_placeholder(captures: dict[str, RunCapture]) -> None:
    """Covers: FR-20, FR-19 (VAL-I04)."""
    reply = outfitting_reply(captures[MAIN])
    assert reply["data"]["payload"]["note"] == QUARANTINE_PLACEHOLDER


# -- determinism fingerprint (NFR-02) --------------------------------------------------------------------------------
def test_fingerprint_ignores_volatile_values_and_catches_numbers(captures: dict[str, RunCapture]) -> None:
    """Covers: NFR-02 (VAL-I04)."""
    reference = fingerprint(captures[MAIN])
    assert fingerprint(captures["co117-approve-opt2"]) != reference

    volatile = good(captures)
    for item in volatile.events:
        item["runId"] = "run-other"
        item["data"].pop("latencyMs", None)
        item["ts"] = "2030-01-01T00:00:00Z"
    volatile.view["proposal"]["options"][0]["narrative"] = "An online narrative written by a model."
    flagged = event(volatile, "guardrail.flagged")["data"]
    flagged["reasons"] = [*flagged["reasons"], "prompt-shields:document-attack"]
    flagged["method"] = "prompt_shields"
    volatile.view["proposal"]["proposalId"] = "prop-other"
    assert fingerprint(volatile) == reference

    changed = good(captures)
    event(changed, "options.ready")["data"]["options"][0]["daysRecovered"] = 7
    assert fingerprint(changed) != reference


# -- HTTP target against a replaying BFF -----------------------------------------------------------------------------
def frame(item: dict[str, Any]) -> str:
    return f"id: {item['seq']}\nevent: {item['type']}\ndata: {json.dumps(item)}\n\n"


class ReplayBff:
    """Replays a captured run like the UI BFF: pings, a dropped stream, and a 502 on the first decision."""

    def __init__(self, capture: RunCapture, change_order_id: str) -> None:
        self.capture = capture
        self.change_order_id = change_order_id
        self.pause_after = next(i for i, e in enumerate(capture.events) if e["type"] == "decision.requested")
        self.decisions: list[dict[str, Any]] = []
        self.resumed_from: list[int] = []
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        run_id = self.capture.run_id
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path == "/api/config":
            return httpx.Response(200, json={"authMode": "dev", "hullId": "H-2601", "changeOrders": []})
        if (request.method, path) == ("POST", "/api/reset"):
            return httpx.Response(200, json={"status": "reset"})
        if (request.method, path) == ("POST", "/api/runs"):
            assert json.loads(request.content) == {"changeOrderId": self.change_order_id}
            return httpx.Response(202, json={"runId": run_id, "status": "RUNNING", "eventsUrl": f"{path}/{run_id}"})
        if path == f"/api/runs/{run_id}/events":
            assert request.headers["accept"] == "text/event-stream"
            last = int(request.headers.get("last-event-id", "-1"))
            self.resumed_from.append(last)
            end = len(self.capture.events) if self.decisions[1:] else self.pause_after + 1
            pending = [e for e in self.capture.events[:end] if e["seq"] > last]
            if len(self.resumed_from) == 1:
                pending = pending[: len(pending) // 2]  # the connection drops halfway
            body = ": ping\n\n" + "".join(frame(e) for e in pending)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)
        if (request.method, path) == ("POST", f"/api/runs/{run_id}/decision"):
            self.decisions.append(json.loads(request.content))
            if len(self.decisions) == 1:
                return httpx.Response(502, json={"error": "orchestrator_unavailable", "message": "submit again"})
            return httpx.Response(200, json=self.capture.commit)
        if path == f"/api/runs/{run_id}":
            return httpx.Response(200, json=self.capture.view)
        if path == f"/api/runs/{run_id}/ledger":
            return httpx.Response(200, json={"runId": run_id, "rows": self.capture.ledger})
        return httpx.Response(404, json={"error": "not_found", "message": path})


async def test_http_target_follows_the_bff_like_the_spa(
    captures: dict[str, RunCapture], scenario_set: ScenarioSet
) -> None:
    """Covers: FR-20, FR-14 (VAL-I04)."""
    scenario = scenario_set.get(MAIN)
    original = captures[MAIN]
    bff = ReplayBff(original, scenario.change_order_id)
    target = HttpTarget("http://bff.test", transport=httpx.MockTransport(bff), retry_delay=0)
    assert await target.open() == {"kind": "http", "baseUrl": "http://bff.test", "authMode": "dev"}
    capture = await target.run(scenario)
    await target.close()

    assert capture.error is None, capture.error
    assert not failed(evaluate(scenario, capture, scenario_set.budgets["http"]))
    assert fingerprint(capture) == fingerprint(original)
    assert capture.events == original.events
    assert set(capture.timings) == {"injectToOptionsMs", "decisionToLedgerMs", "decisionToCompletedMs", "runMs"}

    decision_seq = event(original, "decision.requested")["seq"]
    first_half = (decision_seq + 1) // 2 - 1
    assert bff.resumed_from == [-1, first_half, decision_seq]
    proposal_id = event(original, "decision.requested")["data"]["proposalId"]
    expected = {"proposalId": proposal_id, "decision": "APPROVE", "comment": scenario.decision.comment}
    assert bff.decisions == [{**expected, "optionId": "OPT-1"}] * 2  # resubmitted unchanged after the 502
    assert bff.calls[:2] == ["GET /api/config", "POST /api/reset"]


async def test_http_target_reports_a_stream_that_never_delivers(scenario_set: ScenarioSet) -> None:
    """Covers: FR-20 (VAL-I04)."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/runs" and request.method == "POST":
            return httpx.Response(202, json={"runId": "run-silent", "status": "RUNNING"})
        if request.url.path.endswith("/events"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=": ping\n\n")
        if request.url.path == "/api/runs/run-silent/ledger":
            return httpx.Response(404, json={"error": "not_found", "message": "no run"})
        return httpx.Response(200, json={"authMode": "dev"})

    scenario = scenario_set.get(MAIN)
    target = HttpTarget("http://bff.test", transport=httpx.MockTransport(handler), retry_delay=0)
    await target.open()
    capture = await target.run(scenario)
    await target.close()
    assert capture.run_id == "run-silent"
    assert capture.error is not None and "ended 6 times" in capture.error
    assert capture.ledger == []
    assert {"run.error", "events.sequence"} <= failed(evaluate(scenario, capture, {}))


async def test_http_target_reports_bff_errors(scenario_set: ScenarioSet) -> None:
    """Covers: FR-20 (VAL-I04)."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/reset":
            return httpx.Response(403, json={"error": "forbidden", "message": "the Planner role is required"})
        return httpx.Response(200, json={"authMode": "dev"})

    target = HttpTarget("http://bff.test", transport=httpx.MockTransport(handler), retry_delay=0)
    await target.open()
    capture = await target.run(scenario_set.get(MAIN))
    await target.close()
    assert capture.error == "TargetError: POST /api/reset returned HTTP 403 forbidden: the Planner role is required"


async def test_sse_frames_skip_comments_and_join_data_lines() -> None:
    """Covers: FR-20, FR-14 (VAL-I04)."""

    async def lines() -> AsyncIterator[str]:
        for line in [": ping", "", "id: 3", "event: risk.updated", 'data: {"a":', "data: 1}", "", "data: tail"]:
            yield line

    frames = [f async for f in sse_frames(lines())]
    assert [(f.id, f.event, f.data) for f in frames] == [("3", "risk.updated", '{"a":\n1}'), (None, None, "tail")]


def test_target_without_open_fails_loudly() -> None:
    """Covers: FR-20 (VAL-I04)."""
    with pytest.raises(RuntimeError, match="open"):
        _ = HttpTarget("http://bff.test").client
    assert issubclass(TargetError, Exception)


# -- rehearsal (FR-21) -----------------------------------------------------------------------------------------------
def test_rehearsal_reports_success_rate_p95_and_cost(offline: Path, tmp_path: Path, rehearse: ModuleType) -> None:
    """Covers: FR-21, NFR-01, NFR-03 (VAL-C04)."""
    out = tmp_path / "rehearsal"
    assert rehearse.main(["--runs", "3", "--out", str(out)]) == 0
    report = json.loads((out / "rehearsal.json").read_text(encoding="utf-8"))
    assert report["kind"] == "shipyard-rehearsal" and report["scenario"]["id"] == MAIN
    assert (report["runs"], report["passedRuns"], report["successRate"]) == (3, 3, 1.0)
    assert report["timings"]["runMs"]["n"] == 3 and report["timings"]["runMs"]["p95"] <= 10000
    assert report["usage"]["replans"] == 3
    assert report["usage"]["costPerReplanUsd"] == 0.0 and report["usage"]["tokensPerReplan"] == {}
    assert [v["requirement"] for v in report["verdicts"]] == ["NFR-03", "NFR-01", "NFR-02"]
    assert all(v["passed"] for v in report["verdicts"]) and len(report["fingerprints"]) == 1
    markdown = (out / "rehearsal.md").read_text(encoding="utf-8")
    assert "**PASSED** - 3/3 runs passed (100%)" in markdown and "Cost per replan: **USD 0.0000**" in markdown


def test_rehearsal_cost_per_replan(rehearse: ModuleType) -> None:
    """Covers: FR-21 (VAL-C04)."""
    usage = {
        "tokens": {
            "small": {"calls": 6, "inputTokens": 3000, "outputTokens": 1200},
            "reasoning": {"calls": 1, "inputTokens": 2000, "outputTokens": 1500},
        },
        "fallbacks": {},
    }
    runs = [
        RunResult(MAIN, "run-1", [Check("x", True)], {}, "f", usage),
        RunResult(MAIN, "run-2", [Check("x", True)], {}, "f", {**usage, "fallbacks": {"timeout": 1}}),
    ]
    priced = rehearse.model_usage(runs, 2, {"small": (0.05, 0.40), "reasoning": (0.25, 2.0)})
    assert priced["tokensPerReplan"]["small"] == {"calls": 6.0, "inputTokens": 3000.0, "outputTokens": 1200.0}
    assert priced["costPerReplanUsd"] == pytest.approx(0.00413)
    assert priced["fallbacks"] == {"timeout": 1}
    unpriced = rehearse.model_usage(runs, 2, {"small": (0.05, 0.40)})
    assert unpriced["costPerReplanUsd"] is None and unpriced["missingPrices"] == ["reasoning"]
    assert rehearse.model_usage(runs, 0, {})["costPerReplanUsd"] is None


def test_rehearsal_verdicts(rehearse: ModuleType) -> None:
    """Covers: FR-21, NFR-01, NFR-02, NFR-03 (VAL-C04)."""

    def runs(passed: int, total: int) -> list[RunResult]:
        return [RunResult(MAIN, f"run-{i}", [Check("x", i < passed)], {}, "f", {}) for i in range(total)]

    timings = {"runMs": distribution([100.0] * 20)}
    ok = rehearse.verdicts(runs(19, 20), timings, {"runMs": 10000}, Counter({"f": 19}))
    assert [v["passed"] for v in ok] == [True, True, True]
    assert ok[0]["measured"] == "19/20 = 95%"
    low = rehearse.verdicts(runs(18, 20), {}, {"injectToOptionsMs": 105000}, Counter({"f": 17, "g": 1}))
    assert [v["passed"] for v in low] == [False, False, False]
    assert low[1]["measured"] == "no measurements"


def test_rehearsal_prices_and_percentiles(rehearse: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: FR-21 (VAL-C04)."""
    assert rehearse.parse_price("small=0.05/0.40") == ("small", (0.05, 0.4))
    for wrong in ("small", "small=1", "=1/2", "small=-1/2", "small=a/b"):
        with pytest.raises(Exception, match="DEPLOYMENT=IN/OUT"):
            rehearse.parse_price(wrong)
    assert rehearse.prices_from(["reasoning=1/2"], "small=0.1/0.2, reasoning=3/4") == {
        "small": (0.1, 0.2),
        "reasoning": (1.0, 2.0),
    }
    assert percentile([float(v) for v in range(1, 21)], 95) == 19.0
    assert percentile([5.0], 95) == 5.0
    assert percentile([4.0, 1.0, 3.0, 2.0], 50) == 2.0
    with pytest.raises(ValueError):
        percentile([], 95)
