"""Rehearsal (FR-21, VAL-C04): runs one scenario N times and reports success rate, p95 durations and cost per replan.

    python scripts/rehearse.py                                    # 20 in-process runs (offline LLM, local data)
    python scripts/rehearse.py --runs 5 --base-url http://127.0.0.1:8000
    python scripts/rehearse.py --base-url https://<ui-fqdn> --warmup --price small=0.05/0.40 --price reasoning=0.25/2

Against Azure the script signs in with the ``shipyard-ui`` public client (browser, or ``--device-code``) unless a token
is given with ``--token`` / ``SHIPYARD_ACCESS_TOKEN``; the user needs the ``Planner`` app role. Every run starts with
``POST /api/reset`` and is checked with the evaluation invariants (``evals/invariants.py``).

Verdicts: NFR-03 (at least 95% of the runs pass), NFR-01 (p95 inject -> options <= 105 s and decision -> ledger <= 15 s
over HTTP, p95 run <= 10 s in-process) and NFR-02 (every passing run has the same fingerprint). Cost per replan is the
tower narration tokens (``agent.message`` usage) priced with ``--price DEPLOYMENT=IN/OUT`` in USD per 1M tokens; the
enclave change summary of the Design Change Agent is not reported over A2A and is not included.
The report goes to ``.local/rehearsal/<timestamp>/rehearsal.{json,md}``; the exit code is 0 when every verdict is met.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.report import (  # noqa: E402
    TIMING_LABELS,
    RunResult,
    assess,
    default_output_dir,
    describe_target,
    distribution,
    seconds,
    utc_now,
    write_report,
)
from evals.scenarios import SCENARIO_FILE, Scenario, load_scenarios  # noqa: E402
from evals.targets import Target, add_target_arguments, target_from_args  # noqa: E402

DEFAULT_RUNS = 20
DEFAULT_SCENARIO = "co117-approve-opt1"
SUCCESS_RATE_TARGET = 0.95  # NFR-03
PRICES_VARIABLE = "SHIPYARD_TOKEN_PRICES"  # "small=0.05/0.40,reasoning=0.25/2.00"

Prices = dict[str, tuple[float, float]]


def parse_price(text: str) -> tuple[str, tuple[float, float]]:
    """``DEPLOYMENT=IN/OUT`` with USD per 1M input and output tokens."""
    try:
        deployment, rates = text.split("=", 1)
        price_in, price_out = rates.split("/", 1)
        parsed = (float(price_in), float(price_out))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected DEPLOYMENT=IN/OUT (USD per 1M tokens), got {text!r}") from None
    if not deployment.strip() or min(parsed) < 0:
        raise argparse.ArgumentTypeError(f"expected DEPLOYMENT=IN/OUT with non-negative prices, got {text!r}")
    return deployment.strip(), parsed


def prices_from(values: list[str] | None, environment: str | None) -> Prices:
    items = [item for item in (environment or "").split(",") if item.strip()] + list(values or [])
    return dict(parse_price(item.strip()) for item in items)


def model_usage(results: list[RunResult], replans: int, prices: Prices) -> dict[str, Any]:
    """Mean narration tokens and cost per replan (a run that ranked recovery options)."""
    totals: dict[str, Counter[str]] = {}
    fallbacks: Counter[str] = Counter()
    for result in results:
        for deployment, usage in result.usage.get("tokens", {}).items():
            totals.setdefault(deployment, Counter()).update(usage)
        fallbacks.update(result.usage.get("fallbacks", {}))
    per_replan = {
        deployment: {key: round(count / replans, 1) for key, count in sorted(usage.items())}
        for deployment, usage in sorted(totals.items())
        if replans
    }
    missing = sorted(d for d in per_replan if d not in prices)
    cost = None
    if replans and not missing:
        cost = round(
            sum(
                usage.get("inputTokens", 0) * prices[d][0] / 1e6 + usage.get("outputTokens", 0) * prices[d][1] / 1e6
                for d, usage in per_replan.items()
            ),
            6,
        )
    return {
        "replans": replans,
        "tokensPerReplan": per_replan,
        "prices": {d: {"inputPer1M": p[0], "outputPer1M": p[1]} for d, p in sorted(prices.items())},
        "missingPrices": missing,
        "costPerReplanUsd": cost,
        "fallbacks": dict(sorted(fallbacks.items())),
    }


def verdicts(
    results: list[RunResult], timings: dict[str, Any], budgets: dict[str, float], fingerprints: Counter[str]
) -> list[dict[str, Any]]:
    passed = sum(r.passed for r in results)
    rate = passed / len(results) if results else 0.0
    found = [
        {
            "requirement": "NFR-03",
            "name": f"success rate >= {SUCCESS_RATE_TARGET:.0%}",
            "passed": bool(results) and rate >= SUCCESS_RATE_TARGET,
            "measured": f"{passed}/{len(results)} = {rate:.0%}",
        }
    ]
    for key, budget in budgets.items():
        p95 = (timings.get(key) or {}).get("p95")
        found.append(
            {
                "requirement": "NFR-01",
                "name": f"p95 {TIMING_LABELS.get(key, key)} <= {seconds(budget)}",
                "passed": p95 is not None and p95 <= budget,
                "measured": seconds(p95) if p95 is not None else "no measurements",
            }
        )
    found.append(
        {
            "requirement": "NFR-02",
            "name": "passing runs have one fingerprint",
            "passed": len(fingerprints) == 1,
            "measured": f"{len(fingerprints)} distinct fingerprint{'s' if len(fingerprints) != 1 else ''}",
        }
    )
    return found


async def rehearse(
    target: Target,
    scenario: Scenario,
    budgets_by_target: dict[str, dict[str, float]],
    runs: int,
    prices: Prices,
    pause: float = 0.0,
    progress: Callable[[str], None] = print,
) -> dict[str, Any]:
    started = time.perf_counter()
    info = await target.open()
    budgets = budgets_by_target.get(target.kind, {})
    results: list[RunResult] = []
    replans = 0
    try:
        for index in range(1, runs + 1):
            capture = await target.run(scenario)
            started_event = next((e for e in capture.events if e.get("type") == "run.started"), None)
            for key in ("llmMode", "dataBackend"):
                if started_event and key in (started_event.get("data") or {}):
                    info.setdefault(key, started_event["data"][key])
            replans += any(e.get("type") == "options.ready" for e in capture.events)
            result = assess(scenario, capture, budgets)
            results.append(result)
            measured = ", ".join(
                f"{TIMING_LABELS[key]} {seconds(result.timings[key])}"
                for key in ("injectToOptionsMs", "decisionToLedgerMs", "runMs")
                if key in result.timings
            )
            failed = ", ".join(c.name for c in result.failed_checks)
            progress(
                f"[{index:>{len(str(runs))}}/{runs}] {'pass' if result.passed else 'FAIL'} {result.run_id or '-'} "
                f"{measured}" + (f"  failed: {failed}" if failed else "")
            )
            if pause and index < runs:
                await asyncio.sleep(pause)
    finally:
        await target.close()

    timings = {
        key: distribution([r.timings[key] for r in results if key in r.timings])
        for key in TIMING_LABELS
        if any(key in r.timings for r in results)
    }
    fingerprints = Counter(r.fingerprint for r in results if r.passed and r.fingerprint)
    checks = verdicts(results, timings, budgets, fingerprints)
    passed_runs = sum(r.passed for r in results)
    return {
        "kind": "shipyard-rehearsal",
        "version": 1,
        "generatedAt": utc_now(),
        "durationMs": round((time.perf_counter() - started) * 1000, 1),
        "target": info,
        "scenario": {"id": scenario.id, "title": scenario.title, "changeOrderId": scenario.change_order_id},
        "budgets": budgets,
        "passed": all(v["passed"] for v in checks),
        "runs": len(results),
        "passedRuns": passed_runs,
        "successRate": round(passed_runs / len(results), 4) if results else 0.0,
        "timings": timings,
        "usage": model_usage(results, replans, prices),
        "fingerprints": dict(fingerprints),
        "verdicts": checks,
        "failures": [
            {
                "run": index,
                "runId": r.run_id,
                "error": r.error,
                "failedChecks": [c.dump() for c in r.failed_checks],
            }
            for index, r in enumerate(results, start=1)
            if not r.passed
        ],
        "results": [
            {
                "run": index,
                "runId": r.run_id,
                "passed": r.passed,
                "timings": r.timings,
                "fingerprint": r.fingerprint,
                "usage": r.usage,
            }
            for index, r in enumerate(results, start=1)
        ],
    }


def markdown(report: dict[str, Any]) -> str:
    usage = report["usage"]
    lines = [
        "# Smart Shipyard rehearsal",
        "",
        f"- Generated: {report['generatedAt']}",
        f"- Target: {describe_target(report['target'])}",
        f"- Scenario: {report['scenario']['id']} - {report['scenario']['title']}",
        f"- Result: **{'PASSED' if report['passed'] else 'FAILED'}** - {report['passedRuns']}/{report['runs']} runs "
        f"passed ({report['successRate']:.0%})",
        "",
        "| Requirement | Verdict | Measured |",
        "|---|---|---|",
    ]
    lines += [
        f"| {v['requirement']} {v['name']} | {'pass' if v['passed'] else '**FAIL**'} | {v['measured']} |"
        for v in report["verdicts"]
    ]
    lines += ["", "## Durations", "", "| Measure | n | p50 | p95 | max | mean |", "|---|---|---|---|---|---|"]
    for key, d in report["timings"].items():
        lines.append(
            f"| {TIMING_LABELS.get(key, key)} | {d['n']} | {seconds(d['p50'])} | {seconds(d['p95'])} | "
            f"{seconds(d['max'])} | {seconds(d['mean'])} |"
        )
    lines += ["", "## Model usage per replan", ""]
    if usage["tokensPerReplan"]:
        lines += [
            "| Deployment | Calls | Input tokens | Output tokens | USD per 1M tokens (in / out) |",
            "|---|---|---|---|---|",
        ]
        for deployment, tokens in usage["tokensPerReplan"].items():
            price = usage["prices"].get(deployment)
            rates = f"{price['inputPer1M']} / {price['outputPer1M']}" if price else "not set"
            lines.append(
                f"| {deployment} | {tokens.get('calls', 0)} | {tokens.get('inputTokens', 0)} | "
                f"{tokens.get('outputTokens', 0)} | {rates} |"
            )
        lines.append("")
    else:
        lines += ["No model tokens were reported (offline narration templates).", ""]
    if usage["costPerReplanUsd"] is not None:
        lines.append(f"Cost per replan: **USD {usage['costPerReplanUsd']:.4f}** over {usage['replans']} replans.")
    elif usage["missingPrices"]:
        missing = ", ".join(f"--price {d}=IN/OUT" for d in usage["missingPrices"])
        lines.append(f"Cost per replan: not computed; set {missing} (USD per 1M tokens).")
    else:
        lines.append("Cost per replan: no run reached the ranked options.")
    lines += [
        "",
        "Tower narration only: the Design Change Agent's enclave summary does not report token usage over A2A.",
    ]
    fallbacks = ", ".join(f"{reason} x{count}" for reason, count in usage["fallbacks"].items()) or "none"
    lines += ["", f"Narration fallbacks to templates: {fallbacks}.", "", "## Runs", ""]
    lines += [
        "| # | Run | Result | Inject -> options | Decision -> ledger | Run | Fingerprint |",
        "|---|---|---|---|---|---|---|",
    ]
    for run in report["results"]:
        t = run["timings"]
        lines.append(
            f"| {run['run']} | `{run['runId'] or '-'}` | {'pass' if run['passed'] else '**FAIL**'} | "
            f"{seconds(t.get('injectToOptionsMs'))} | {seconds(t.get('decisionToLedgerMs'))} | "
            f"{seconds(t.get('runMs'))} | `{(run['fingerprint'] or '-')[:12]}` |"
        )
    if report["failures"]:
        lines += ["", "## Failures", ""]
        for failure in report["failures"]:
            reasons = [f"`{c['name']}`: {c['detail']}" for c in failure["failedChecks"]]
            if failure["error"]:
                reasons.insert(0, f"error: {failure['error']}")
            lines.append(f"- Run {failure['run']} `{failure['runId'] or '-'}`: " + "; ".join(reasons))
    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python scripts/rehearse.py",
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS, help=f"number of runs (default {DEFAULT_RUNS})")
    parser.add_argument("--scenario", default=DEFAULT_SCENARIO, help=f"scenario ID (default {DEFAULT_SCENARIO})")
    parser.add_argument(
        "--price",
        action="append",
        metavar="DEPLOYMENT=IN/OUT",
        help=f"USD per 1M input/output tokens of a model deployment; repeatable (also ${PRICES_VARIABLE})",
    )
    parser.add_argument("--pause", type=float, default=0.0, help="seconds between runs")
    parser.add_argument("--out", type=Path, help="report folder (default: .local/rehearsal/<timestamp>)")
    parser.add_argument("--scenarios-file", type=Path, default=SCENARIO_FILE, help=argparse.SUPPRESS)
    add_target_arguments(parser)
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    try:
        args.prices = prices_from(args.price, os.environ.get(PRICES_VARIABLE))
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    scenario_set = load_scenarios(args.scenarios_file)
    try:
        scenario = scenario_set.get(args.scenario)
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2
    out = args.out or default_output_dir("rehearsal")
    target = target_from_args(args, state_root=out / "state" if args.keep_state else None)
    print(f"Rehearsing {scenario.id} {args.runs} times on {target.kind} {args.base_url or ''}".rstrip())
    report = asyncio.run(rehearse(target, scenario, scenario_set.budgets, args.runs, args.prices, args.pause))
    json_path, markdown_path = write_report(out, "rehearsal", report, markdown(report))
    print()
    for verdict in report["verdicts"]:
        print(
            f"{'pass' if verdict['passed'] else 'FAIL'} {verdict['requirement']} {verdict['name']}: "
            f"{verdict['measured']}"
        )
    usage = report["usage"]
    cost = usage["costPerReplanUsd"]
    if cost is not None:
        print(f"cost per replan: USD {cost:.4f}")
    elif usage["missingPrices"]:
        print(f"cost per replan: set --price for {', '.join(usage['missingPrices'])}")
    print(f"\n{'PASSED' if report['passed'] else 'FAILED'} on {describe_target(report['target'])}")
    print(f"Report: {json_path}\n        {markdown_path}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
