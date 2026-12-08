"""Evaluation runner (FR-20, VAL-I04): runs the scenario set, checks the run invariants, writes JSON + Markdown.

    python -m evals.run_evals                                   # in-process: offline LLM, local data, every scenario
    python -m evals.run_evals --scenario co117-approve-opt1 --repeat 3
    python -m evals.run_evals --base-url http://127.0.0.1:8000  # local multi-process demo (run_local.py --serve)
    python -m evals.run_evals --base-url https://<ui-fqdn>      # Azure: signs in with the shipyard-ui public client
    python -m evals.run_evals --base-url https://<ui-fqdn> --baseline .local/evals/<timestamp>/report.json

``--baseline`` compares the fingerprints with an earlier report, for example an offline run against Azure (NFR-02).
Reports go to ``.local/evals/<timestamp>/report.{json,md}``. The exit code is 0 when every invariant holds.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from evals.report import (
    ScenarioResult,
    assess,
    default_output_dir,
    describe_target,
    determinism_checks,
    eval_markdown,
    eval_report,
    load_baseline,
    seconds,
    write_report,
)
from evals.scenarios import SCENARIO_FILE, Scenario, ScenarioSet, load_scenarios
from evals.targets import RunCapture, Target, add_target_arguments, target_from_args


def complete_target_info(info: dict[str, Any], capture: RunCapture) -> None:
    """The HTTP target learns the LLM mode and data backend from the first ``run.started`` event."""
    started = next((e for e in capture.events if e.get("type") == "run.started"), None)
    if started is not None:
        for key in ("llmMode", "dataBackend"):
            if key in (started.get("data") or {}):
                info.setdefault(key, started["data"][key])


async def run_suite(
    target: Target,
    scenario_set: ScenarioSet,
    scenarios: list[Scenario],
    repeat: int = 1,
    baseline: dict[str, str] | None = None,
    progress: Callable[[str], None] = print,
) -> dict[str, Any]:
    started = time.perf_counter()
    info = await target.open()
    budgets = scenario_set.budgets.get(target.kind, {})
    results: list[ScenarioResult] = []
    try:
        for scenario in scenarios:
            result = ScenarioResult(scenario)
            for index in range(1, repeat + 1):
                capture = await target.run(scenario)
                complete_target_info(info, capture)
                run = assess(scenario, capture, budgets)
                result.runs.append(run)
                failed = ", ".join(c.name for c in run.failed_checks)
                progress(
                    f"{'pass' if run.passed else 'FAIL'} {scenario.id} [{index}/{repeat}] {run.run_id or '-'} "
                    f"run {seconds(run.timings.get('runMs'))}" + (f"  failed: {failed}" if failed else "")
                )
            result.checks = determinism_checks(result, baseline)
            results.append(result)
    finally:
        await target.close()
    return eval_report(info, budgets, results, round((time.perf_counter() - started) * 1000, 1))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m evals.run_evals",
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--scenario", action="append", dest="scenarios", metavar="ID", help="repeatable; default all")
    parser.add_argument("--repeat", type=int, default=1, help="runs per scenario; more than 1 checks determinism")
    parser.add_argument("--baseline", type=Path, help="earlier report.json whose fingerprints must match (NFR-02)")
    parser.add_argument("--scenarios-file", type=Path, default=SCENARIO_FILE, help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path, help="report folder (default: .local/evals/<timestamp>)")
    parser.add_argument("--list", action="store_true", help="list the scenarios and exit")
    add_target_arguments(parser)
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    scenario_set = load_scenarios(args.scenarios_file)
    if args.list:
        for scenario in scenario_set.scenarios:
            print(f"{scenario.id:<22} {scenario.title}")
        return 0
    try:
        scenarios = scenario_set.select(args.scenarios)
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2
    baseline = load_baseline(args.baseline) if args.baseline else None
    out = args.out or default_output_dir("evals")
    target = target_from_args(args, state_root=out / "state" if args.keep_state else None)
    report = asyncio.run(run_suite(target, scenario_set, scenarios, args.repeat, baseline))
    json_path, markdown_path = write_report(out, "report", report, eval_markdown(report))
    summary = report["summary"]
    print(
        f"\n{'PASSED' if report['passed'] else 'FAILED'}: {summary['passedScenarios']}/{summary['scenarios']} "
        f"scenarios, {summary['passedRuns']}/{summary['runs']} runs, "
        f"{summary['checks'] - summary['failedChecks']}/{summary['checks']} checks on "
        f"{describe_target(report['target'])}\nReport: {json_path}\n        {markdown_path}"
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
