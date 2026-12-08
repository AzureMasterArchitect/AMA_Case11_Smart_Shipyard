"""Results and reports of the evaluation runner and the rehearsal (JSON + Markdown)."""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.invariants import Check, evaluate, fingerprint, narration_usage
from evals.scenarios import Scenario
from evals.targets import REPO_ROOT, RunCapture

TIMING_LABELS = {
    "injectToOptionsMs": "inject -> options",
    "decisionToLedgerMs": "decision -> ledger",
    "decisionToCompletedMs": "decision -> completed",
    "runMs": "run",
}


@dataclass
class RunResult:
    scenario_id: str
    run_id: str | None
    checks: list[Check]
    timings: dict[str, float]
    fingerprint: str | None
    usage: dict[str, Any]
    error: str | None = None

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    @property
    def failed_checks(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]

    def dump(self) -> dict[str, Any]:
        return {
            "scenarioId": self.scenario_id,
            "runId": self.run_id,
            "passed": self.passed,
            "error": self.error,
            "timings": self.timings,
            "fingerprint": self.fingerprint,
            "usage": self.usage,
            "checks": [c.dump() for c in self.checks],
        }


def assess(scenario: Scenario, capture: RunCapture, budgets: dict[str, float]) -> RunResult:
    return RunResult(
        scenario_id=scenario.id,
        run_id=capture.run_id,
        checks=evaluate(scenario, capture, budgets),
        timings=dict(capture.timings),
        fingerprint=fingerprint(capture) if capture.events else None,
        usage=narration_usage(capture),
        error=capture.error,
    )


@dataclass
class ScenarioResult:
    scenario: Scenario
    runs: list[RunResult] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)  # across runs: determinism

    @property
    def passed(self) -> bool:
        return bool(self.runs) and all(r.passed for r in self.runs) and all(c.passed for c in self.checks)

    @property
    def fingerprint(self) -> str | None:
        return next((r.fingerprint for r in self.runs if r.fingerprint), None)


def determinism_checks(result: ScenarioResult, baseline: dict[str, str] | None = None) -> list[Check]:
    """NFR-02: one fingerprint across the repeats of a scenario and, with a baseline report, across modes."""
    prints = [r.fingerprint for r in result.runs]
    checks = []
    if len(prints) > 1:
        distinct = len(set(prints))
        checks.append(
            Check(
                "determinism.repeat",
                distinct == 1 and None not in prints,
                f"{len(prints)} runs, {distinct} distinct fingerprint{'s' if distinct != 1 else ''}",
            )
        )
    if baseline is not None and result.scenario.id in baseline:
        want = baseline[result.scenario.id]
        same = bool(prints) and all(p == want for p in prints)
        checks.append(
            Check("determinism.baseline", same, f"{'matches' if same else 'differs from'} baseline {want[:12]}")
        )
    return checks


def load_baseline(path: Path) -> dict[str, str]:
    """Scenario fingerprints of an earlier evaluation report (for example offline vs Azure)."""
    report = json.loads(path.read_text(encoding="utf-8"))
    return {s["id"]: s["fingerprint"] for s in report.get("scenarios", []) if s.get("fingerprint")}


# -- numbers ---------------------------------------------------------------------------------------------------------
def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile (p95 of 20 runs is the 19th fastest)."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def distribution(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {
        "n": len(values),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "max": max(values),
        "mean": round(statistics.fmean(values), 1),
    }


def seconds(ms: float | None) -> str:
    return "-" if ms is None else f"{ms / 1000:.1f} s"


# -- files -----------------------------------------------------------------------------------------------------------
def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_output_dir(kind: str) -> Path:
    return REPO_ROOT / ".local" / kind / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


def write_report(directory: Path, stem: str, document: dict[str, Any], markdown: str) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / f"{stem}.json"
    markdown_path = directory / f"{stem}.md"
    json_path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown_path.write_text(markdown, encoding="utf-8")
    return json_path, markdown_path


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def describe_target(target: dict[str, Any]) -> str:
    where = target.get("baseUrl") or "this process"
    return (
        f"{target.get('kind')} ({where}; LLM mode {target.get('llmMode', '?')}, "
        f"data backend {target.get('dataBackend', '?')})"
    )


# -- evaluation report -----------------------------------------------------------------------------------------------
def eval_report(
    target: dict[str, Any], budgets: dict[str, float], results: list[ScenarioResult], duration_ms: float
) -> dict[str, Any]:
    runs = [r for s in results for r in s.runs]
    checks = [c for r in runs for c in r.checks] + [c for s in results for c in s.checks]
    return {
        "kind": "shipyard-evals",
        "version": 1,
        "generatedAt": utc_now(),
        "durationMs": duration_ms,
        "target": target,
        "budgets": budgets,
        "passed": bool(results) and all(s.passed for s in results),
        "summary": {
            "scenarios": len(results),
            "passedScenarios": sum(s.passed for s in results),
            "runs": len(runs),
            "passedRuns": sum(r.passed for r in runs),
            "checks": len(checks),
            "failedChecks": sum(not c.passed for c in checks),
        },
        "scenarios": [
            {
                "id": s.scenario.id,
                "title": s.scenario.title,
                "changeOrderId": s.scenario.change_order_id,
                "passed": s.passed,
                "fingerprint": s.fingerprint,
                "checks": [c.dump() for c in s.checks],
                "runs": [r.dump() for r in s.runs],
            }
            for s in results
        ],
    }


def eval_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# Smart Shipyard evaluation report",
        "",
        f"- Generated: {report['generatedAt']}",
        f"- Target: {describe_target(report['target'])}",
        f"- Result: **{'PASSED' if report['passed'] else 'FAILED'}** - {summary['passedScenarios']}/"
        f"{summary['scenarios']} scenarios, {summary['passedRuns']}/{summary['runs']} runs, "
        f"{summary['checks'] - summary['failedChecks']}/{summary['checks']} checks",
        "",
        "| Scenario | Change order | Runs passed | Result | Inject -> options | Decision -> ledger | Run "
        "| Fingerprint |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for scenario in report["scenarios"]:
        runs = scenario["runs"]
        last = runs[-1]["timings"] if runs else {}
        passed = sum(r["passed"] for r in runs)
        lines.append(
            f"| {scenario['id']} | {scenario['changeOrderId']} | {passed}/{len(runs)} | "
            f"{'pass' if scenario['passed'] else '**FAIL**'} | {seconds(last.get('injectToOptionsMs'))} | "
            f"{seconds(last.get('decisionToLedgerMs'))} | {seconds(last.get('runMs'))} | "
            f"`{(scenario['fingerprint'] or '-')[:12]}` |"
        )
    failures = [
        (scenario["id"], run.get("runId"), check)
        for scenario in report["scenarios"]
        for run in [*scenario["runs"], {"runId": "all runs", "checks": scenario["checks"]}]
        for check in run["checks"]
        if not check["passed"]
    ]
    lines += ["", "## Failed checks", ""]
    lines += [f"- **{sid}** `{rid}` `{c['name']}`: {_cell(c['detail'])}" for sid, rid, c in failures] or ["None."]
    lines += ["", "## Checks", ""]
    for scenario in report["scenarios"]:
        lines += [f"### {scenario['id']}: {scenario['title']}", ""]
        for index, run in enumerate(scenario["runs"], start=1):
            lines += [f"Run {index} `{run['runId']}`:", "", "| Check | Result | Detail |", "|---|---|---|"]
            lines += [
                f"| {c['name']} | {'pass' if c['passed'] else '**FAIL**'} | {_cell(c['detail'])} |"
                for c in run["checks"]
            ]
            lines.append("")
        for check in scenario["checks"]:
            lines.append(f"- {check['name']}: {'pass' if check['passed'] else '**FAIL**'} - {check['detail']}")
        if scenario["checks"]:
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
