"""Cloud validation against a deployed environment (VAL-I04 on Azure; NFR-01 budgets per run).

Skipped unless ``SHIPYARD_E2E=1`` and ``SHIPYARD_BASE_URL`` (the UI URL, ``azd env get-value UI_URL``) are set::

    SHIPYARD_E2E=1 SHIPYARD_BASE_URL=https://<ui-fqdn> pytest tests/e2e -m azure -s

The test signs in with the ``shipyard-ui`` public client (a browser window, or the device code flow with
``SHIPYARD_DEVICE_CODE=1``) unless ``SHIPYARD_ACCESS_TOKEN`` holds a token for ``<UI_APP_ID_URI>/user_impersonation``.
The signed-in user needs the ``Planner`` app role. Every scenario starts with ``POST /api/reset``.

Covers: FR-20 (VAL-I04), NFR-01, NFR-02 (with ``SHIPYARD_BASELINE=<report.json>`` of an offline run).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evals.report import default_output_dir, eval_markdown, load_baseline, write_report
from evals.run_evals import run_suite
from evals.scenarios import load_scenarios
from evals.targets import BearerAuth, HttpTarget

BASE_URL = os.environ.get("SHIPYARD_BASE_URL", "")

pytestmark = [
    pytest.mark.azure,
    pytest.mark.skipif(
        os.environ.get("SHIPYARD_E2E") != "1" or not BASE_URL,
        reason="cloud validation: set SHIPYARD_E2E=1 and SHIPYARD_BASE_URL=https://<ui-fqdn>",
    ),
]


async def test_every_scenario_holds_its_invariants_on_the_deployment() -> None:
    """Covers: FR-20, NFR-01, NFR-02 (VAL-I04, VAL-C03)."""
    scenario_set = load_scenarios()
    auth = BearerAuth(
        os.environ.get("SHIPYARD_ACCESS_TOKEN"), device_code=os.environ.get("SHIPYARD_DEVICE_CODE") == "1"
    )
    baseline_path = os.environ.get("SHIPYARD_BASELINE")
    baseline = load_baseline(Path(baseline_path)) if baseline_path else None
    report = await run_suite(
        HttpTarget(BASE_URL, auth, warmup=True), scenario_set, scenario_set.scenarios, baseline=baseline
    )
    json_path, _ = write_report(default_output_dir("evals"), "report", report, eval_markdown(report))
    failures = [
        f"{scenario['id']} {check['name']}: {check['detail']}"
        for scenario in report["scenarios"]
        for run in scenario["runs"]
        for check in [*run["checks"], *scenario["checks"]]
        if not check["passed"]
    ]
    assert report["passed"], f"see {json_path}: " + "; ".join(failures)
