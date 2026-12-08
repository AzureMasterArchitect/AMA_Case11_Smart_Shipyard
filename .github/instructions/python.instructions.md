---
description: "Python conventions for the Smart Shipyard services, shared package, scripts, hooks and tests"
applyTo: "**/*.py"
---
# Python

- Python 3.12 (CON-02) with type hints and Pydantic v2 contracts (NFR-09). Modules start with
  `from __future__ import annotations`, except where a framework reads real annotations at runtime (the Azure
  Functions entry points `function_app.py`).
- `ruff check .` and `ruff format --check .` are clean (line length 120; rules E, F, W, I, B, UP, S, ASYNC). Use
  `# noqa: <code>` only on the line that needs it.
- The contracts in `src/shared/shipyard_common/contracts.py` are authoritative; a change updates
  `Specification/06-interfaces.md` in the same change. The function apps get `shipyard_common` vendored by
  `scripts/vendor_shared.py`; never commit the vendored copies.
- Deterministic code computes every number (`planning`, `scheduling`, `solver_core`, `ranking`). Models write prose
  only from facts that code builds, and the narration check falls back to templates. Never set `temperature`.
  `LLM_MODE=offline` gives the same numbers (NFR-02).
- Settings come from `shipyard_common.config.get_settings()` and credentials from `credential()` (managed identity in
  Azure). No secrets, keys or connection strings in code (SEC-01).
- Local and Azure modes share one interface: `LLM_MODE` (`offline` or `online`), `DATA_BACKEND` (`local` or
  `azure`) and `AUTH_MODE` (`entra` or `dev`; `dev` only with local data). Everything runs without Azure (NFR-07).
- Partner replies are data: flagged text never reaches facts, prompts or logs (SEC-07). Only the Orchestrator writes
  `proposals`; agents never write schedules, the ledger or permits (SEC-02).
- Pin dependencies with `==` in each service's `requirements.txt`, matching `requirements-dev.txt` and
  `src/shared/pyproject.toml` (CON-05).
- OpenTelemetry span processors subclass `opentelemetry.sdk.trace.SpanProcessor`. With mssql-python, keep the default
  `use_prepare=True` for parameterised `cursor.execute`, and match errors on their message text (they carry no SQL
  error number).
- Code, comments, logs and UI text are in English (CON-01).
