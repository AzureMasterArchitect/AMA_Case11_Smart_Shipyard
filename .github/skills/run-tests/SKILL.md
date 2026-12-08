---
name: run-tests
description: 'Run the Smart Shipyard quality gates exactly as CI does (ruff lint and format check, pytest, strict requirement traceability, the offline evaluation set, Bicep build and lint) with one cross-platform script, or run a targeted subset of the tests. Use when asked to run the tests, lint or format the code, check that CI will pass, verify a change before committing, reproduce a CI failure or fix failing tests.'
argument-hint: 'Gates to run (default: all), for example --only python or --skip bicep, or a pytest path such as tests/orchestrator'
---

# Run the tests and quality gates

[`scripts/ci_gates.py`](./scripts/ci_gates.py) runs the commands of [`.github/workflows/ci.yml`](../../workflows/ci.yml)
in CI order and with the CI environment (`LLM_MODE=offline`, `DATA_BACKEND=local`). It prints the toolchain it found
and a PASS/FAIL summary, and exits non-zero when a gate fails. No gate needs Azure (NFR-07).

| Gate | Command | Checks |
|---|---|---|
| `ruff-check` | `ruff check .` | Lint rules of `pyproject.toml` (NFR-09) |
| `ruff-format` | `ruff format --check .` | Formatting |
| `pytest` | `python -m pytest` | Unit, golden-scenario, integration and infrastructure tests |
| `traceability` | `python scripts/spec_traceability.py --strict --json .local/ci/traceability.json` | Every requirement is covered and every test names its IDs |
| `evals` | `python -m evals.run_evals --out .local/ci/evals` | The five evaluation scenarios and their invariants (FR-20) |
| `bicep-build` | `bicep build infra/main.bicep --stdout > /dev/null` | The templates compile (DEP-02) |
| `bicep-lint` | `bicep lint infra/main.bicep` | No linter errors |

## When to use

- Before every commit or pull request, and after a merge or rebase.
- To reproduce a failing CI run locally.
- To run only the tests of the area you changed while you iterate.

## Procedure

1. **Prepare the environment** (once): Python 3.12 with the development requirements.

   ```bash
   python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
   python -m pip install -r requirements-dev.txt
   ```

   The Bicep gates need the Bicep CLI (CI uses v0.48.1); the script also finds the copy that azd downloads to
   `~/.azd/bin`. Node.js is optional: without it the SPA tests skip, but CI runs them.
2. **Iterate on your area** with pytest. `pyproject.toml` already sets `-q --import-mode=importlib` and the `src/*`
   import paths:

   ```bash
   python -m pytest tests/orchestrator -x                  # one folder, stop at the first failure
   python -m pytest tests/shared/test_scenario_golden.py -k co117 -vv
   python -m pytest --lf                                   # the tests that failed last time
   ```

3. **Run every gate** before you commit:

   ```bash
   python .github/skills/run-tests/scripts/ci_gates.py                 # all seven gates
   python .github/skills/run-tests/scripts/ci_gates.py --quiet         # print the output of failing gates only
   python .github/skills/run-tests/scripts/ci_gates.py --only python --fail-fast
   python .github/skills/run-tests/scripts/ci_gates.py --skip bicep    # no Bicep CLI on this machine
   python .github/skills/run-tests/scripts/ci_gates.py --fix           # apply ruff fixes and formatting first
   ```

   `--list` shows the gates and the groups `ruff`, `python` and `bicep`. The reports go to `.local/ci/` (git-ignored),
   like the `ci-reports` artifact of CI.
4. **Fix each failure at its cause:**
   - *ruff*: run with `--fix`, then fix the rest by hand. Use `# noqa: <code>` only on the line that needs it, with a
     reason.
   - *Golden numbers* (`tests/shared/test_scenario_golden.py`, the `evals` gate): a changed number means the
     deterministic core or the seed data changed. Revert an unintended change; for an intended one follow the
     [`seed-data`](../seed-data/SKILL.md) skill.
   - *traceability*: follow the [`check-traceability`](../check-traceability/SKILL.md) skill.
   - *Bicep and `tests/infra`*: follow the [`validate-bicep`](../validate-bicep/SKILL.md) skill.
5. **Optional checks** that CI does not run:
   - `SHIPYARD_APIM_DOTNET=1 python -m pytest tests/infra/test_allowlist_policy.py` compiles the APIM policy
     expressions with the .NET SDK and compares them with `allowlist.py` (downloads a package from NuGet).
   - `SHIPYARD_AZD_SCHEMA=<local copy of azure.yaml.json> python -m pytest tests/infra/test_azure_yaml.py` validates
     `azure.yaml` against the azd schema (needs `jsonschema`).
   - Checks against a deployment: see the [`deploy-with-azd`](../deploy-with-azd/SKILL.md) skill.
6. **Report** the summary of the script, the skipped tests with their reasons (`python -m pytest -rs`) and every
   `WARNING` line of the pre-flight (Python, Bicep or Node.js differs from CI).

## Rules

- Never weaken a gate to get green: no new `skip` or `xfail`, no lowered thresholds, no edited golden numbers, no
  broader ruff ignores.
- Tests that need Azure are marked `azure` and skip unless `SHIPYARD_E2E=1`; the script clears that variable, as CI
  does.
- Don't commit `.local/`: it holds the reports and the local state.

## References

- [`scripts/ci_gates.py`](./scripts/ci_gates.py): the gate runner (`--help` lists every option).
- [CI workflow](../../workflows/ci.yml) and [`pyproject.toml`](../../../pyproject.toml): the authoritative gates and
  tool settings.
- [Test conventions](../../instructions/tests.instructions.md).
