---
description: "Test conventions for Smart Shipyard: Covers docstrings, offline tests, golden numbers and Azure-marked tests"
applyTo: "tests/**,evals/**"
---
# Tests and evaluations

- Every `test_*` function names the IDs it covers in its docstring, or inherits them from the module docstring:
  `"""Covers: FR-05, SEC-06 (VAL-U02)."""`. The IDs must exist in the specifications;
  `python scripts/spec_traceability.py --strict` fails otherwise (`check-traceability` skill).
- Tests run without Azure credentials (NFR-07); CI sets `LLM_MODE=offline` and `DATA_BACKEND=local`. Use the
  in-process adapters, fakes, `httpx.MockTransport` and `tmp_path`, never Azure or the network. Tests that need a
  deployment live in `tests/e2e`, are marked `azure` and skip unless `SHIPYARD_E2E=1`.
- A test that needs an optional tool skips with the reason when the tool is missing (Bicep CLI, Node.js, .NET with
  `SHIPYARD_APIM_DOTNET=1`). CI provides Bicep and Node.js.
- pytest runs with `--import-mode=importlib` and the `src/*` paths of `pyproject.toml`; test folders have no
  `__init__.py`. Load scripts and hooks by path with `tests/infra/support.py` (`load_module`). `asyncio_mode` is
  `auto`, so `async def test_*` needs no decorator.
- The golden numbers of Specification/05 §8 are asserted exactly in `tests/shared/test_scenario_golden.py` and in
  `evals/scenarios.json`. Never loosen or regenerate them to make a test pass (`seed-data` skill).
- One behaviour per test, with a name that states it (`test_missing_token_is_401`).
- The infrastructure tests read tables of Specification/08 through `spec_section()` and `table_rows()`; change
  `tests/infra/support.py` together with a table format.
- Ruff ignores the `S` and `B` rules in `tests/` and the `S` rules in `evals/`; everything else applies.
- Run the gates with the `run-tests` skill.
