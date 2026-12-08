---
name: run-local-demo
description: 'Run the Smart Shipyard demo on the local machine without Azure: one in-process run of a change order (CO-117, CO-118, CO-119), pause and resume at the planner decision, or every service over HTTP with the control tower UI on localhost, plus the evaluation set and the rehearsal against the local stack. Use when asked to run, try, demo or debug the system locally, reproduce a run, check the UI in a browser, start the services, or verify a change end to end before deploying.'
argument-hint: 'Change order and decision (for example CO-117 --approve OPT-1), or serve to start every service'
---

# Run the demo locally

[`scripts/run_local.py`](../../../scripts/run_local.py) runs the whole system without Azure (NFR-07): local JSON
state in `.local/state`, offline templates instead of models (`LLM_MODE=offline`) and a fixed dev principal
(`AUTH_MODE=dev`). The numbers are the same as in Azure (NFR-02).

## When to use

- To see a change end to end before you push or deploy.
- To reproduce or debug a run, an event sequence or a UI problem.
- To run the evaluation set or the rehearsal against real HTTP, A2A, MCP and SSE without a deployment.

## Procedure

1. **Prepare** (once): `python -m venv .venv`, activate it, then `python -m pip install -r requirements-dev.txt`.
2. **Run one change order in-process** (about 10 seconds):

   ```bash
   python scripts/run_local.py --reset --change-order CO-117 --approve OPT-1
   ```

   It prints the event stream, then the ranked options and the commit. Check these lines against the golden numbers
   of [Specification/05 §8](../../../Specification/05-data-model-and-mock-data.md); the IDs differ per run:

   ```text
   Proposal prop-…: 11 days at risk
     option  strategy             recovered  late   cost (USD)   score (USD)  delivery
     OPT-1   resequence_overtime         8d    3d      336,000     8,064,000  2027-01-06
     OPT-2   dock_swap                  11d    0d      490,000     7,560,000  2027-01-03
     OPT-3   absorb                      5d    6d            0     5,250,000  2027-01-09
   Commit API: cmt-…, schedule version 2, hull amber
   Run run-…: COMPLETED
   ```

   `--verbose` adds the event details. `CO-118` is the backup scenario (5 days at risk); `CO-119` ends with "no
   recovery needed" and no decision.
3. **Pause and resume.** Without `--approve` or `--reject` the run stops at the planner decision and prints the
   command to resume it from its checkpoint:

   ```bash
   python scripts/run_local.py --change-order CO-117
   python scripts/run_local.py --run-id <run-id> --reject --comment "Too expensive"
   ```

4. **Start every service** over HTTP (multi-process mode):

   ```bash
   python scripts/run_local.py --serve --reset
   ```

   Open `http://127.0.0.1:8000`: you are signed in as "Local Developer (dev auth)" with the planner and safety
   officer permissions. The other services listen on 8081 (design agent), 8082 (partners), 8083 (solver), 8084 (yard
   tools), 8085 (Commit API) and 8088 (orchestrator). "Ports already in use" means that another stack is running;
   stop it, or start a second one with `--port-offset 100` (UI on 8100) and its own `LOCAL_STATE_DIR`, for example
   `LOCAL_STATE_DIR=.local/state-100`. Press Ctrl+C to stop every process.
5. **Drive the local stack** from a second terminal. No token is needed with dev auth:

   ```bash
   python -m evals.run_evals --base-url http://127.0.0.1:8000           # five scenarios; reports in .local/evals/
   python scripts/rehearse.py --runs 5 --base-url http://127.0.0.1:8000 # success rate and p95 durations
   ```

   Without `--base-url` both run in-process. A browser automation (for example Playwright) can open the UI on
   localhost; the UI sends `Content-Security-Policy` with `style-src 'self'`, so launch the browser with CSP bypass
   if the automation injects styles.
6. **Reset** with `--reset` (also in combination with `--serve`), or with **Reset demo** in the UI. Reset restores the
   seed state and keeps the ledger, as in Azure.

## Rules

- Local mode is for development and rehearsal only: `AUTH_MODE=dev` is refused with `DATA_BACKEND=azure`.
- Different numbers than in Specification/05 §8 are a defect, not noise; run
  `python -m pytest tests/shared/test_scenario_golden.py` and see the [`seed-data`](../seed-data/SKILL.md) skill.
- Don't commit `.local/`.

## References

- [README "Run locally"](../../../README.md#run-locally-no-azure) and the docstring of
  [`run_local.py`](../../../scripts/run_local.py).
- [Specification/03-architecture.md](../../../Specification/03-architecture.md) section 8 (local mode) and
  [06-interfaces.md](../../../Specification/06-interfaces.md) section 9 (configuration and local switches).
- [`evals/run_evals.py`](../../../evals/run_evals.py) and [`scripts/rehearse.py`](../../../scripts/rehearse.py).
