# Copilot instructions for Smart Shipyard

Smart Shipyard is a reference implementation of agentic production planning for a shipyard on Azure: a Microsoft
Agent Framework orchestrator with four tower agents, an enclave design agent and mock partners over A2A, an OR-Tools
solver, MCP yard tools, a control tower UI and a Schedule Commit API. Everything is Python 3.12 and deploys with Bicep
and the Azure Developer CLI. The documents in `Specification/` define the behaviour; the code implements them.

## Always

- **Specification first (CON-07).** A behavioural change updates the relevant document in `Specification/`, with its
  requirement IDs, before or with the code. `Specification/README.md` has the document map and the conventions.
- **English only (CON-01)** for code, comments, documentation and UI text.
- **Numbers come from code.** Deterministic code computes every day, cost, score and ranking; models only write prose
  from facts that code builds. The golden numbers of `Specification/05-data-model-and-mock-data.md` §8 hold in every
  mode (NFR-02).
- **Traceability.** Every test names the IDs it covers: `"""Covers: FR-05, SEC-06 (VAL-U02)."""`.
- **Security by identity.** Agents propose, people commit: only a planner's delegated token commits a schedule
  (SEC-03), agents have read-only data access (SEC-02), there are no secrets in code or settings (SEC-01), the data
  plane stays private (SEC-10) and partner text is data, never instructions (SEC-07).
- **Offline first.** Tests and the local runner need no Azure (NFR-07). Never run `azd up`, `azd provision`,
  `azd deploy` or `azd down` unless the user asks; they create or delete billable resources.
- **Scope.** Don't add components that `Specification/01-overview-and-scope.md` lists as out of scope (CON-08).
  Documents 09–13 of the document map are not written yet.

## Repository map

| Path | Content |
|---|---|
| `Specification/` | Requirements, architecture, decisions, data model, interfaces, agents, infrastructure |
| `src/shared/shipyard_common/` | Shared package: contracts, deterministic decision core, auth, config, store, events, telemetry |
| `src/orchestrator/` | Orchestrator workflow, run driver, narration and the four tower agents |
| `src/design_change_agent/`, `src/partners/` | A2A agents: enclave Design-Change Impact Agent and mock subcontractors |
| `src/solver/` | OR-Tools CP-SAT constraint solver |
| `src/ui/` | Control tower backend-for-frontend and single-page app |
| `src/yard_tools/`, `src/commit_api/` | Function apps: MCP yard tools; Schedule Commit API and permits |
| `src/data_seed/`, `data/` | Seeding job and synthetic data |
| `infra/`, `azure.yaml` | Bicep templates, APIM policies and Python azd hooks |
| `scripts/`, `evals/` | Local runner, rehearsal, seed generator, traceability, vendoring; evaluation set |
| `tests/` | pytest suites per component, infrastructure and cloud end-to-end tests |

## Commands

```bash
python -m pip install -r requirements-dev.txt                                # in a Python 3.12 virtual environment
python .github/skills/run-tests/scripts/ci_gates.py                          # every CI gate
python -m pytest tests/<area> -x                                             # one area while iterating
python scripts/run_local.py --reset --change-order CO-117 --approve OPT-1   # one run in-process, no Azure
python scripts/run_local.py --serve --reset                                  # every service; UI on http://127.0.0.1:8000
```

## Agents and skills

| Custom agent | Owns |
|---|---|
| [Spec Architect](agents/spec-architect.agent.md) | `Specification/` and implementation briefs |
| [Infra Engineer](agents/infra-engineer.agent.md) | `infra/`, `azure.yaml`, hooks, RBAC, networking, model deployments |
| [Agent Developer](agents/agent-developer.agent.md) | Orchestrator, agents, partners, solver, decision core, narration, evaluations |
| [Platform Developer](agents/platform-developer.agent.md) | UI, yard tools, Commit API, seeding and data, shared platform modules, scripts, pins |
| [Validator](agents/validator.agent.md) | Read-only validation: gates, traceability, golden numbers, deployment checks |

| Skill | Use |
|---|---|
| [run-tests](skills/run-tests/SKILL.md) | Run the CI gates locally (`ci_gates.py`) or a subset of the tests |
| [validate-bicep](skills/validate-bicep/SKILL.md) | Build, lint and check the infrastructure against Specification/08 |
| [check-traceability](skills/check-traceability/SKILL.md) | Requirement coverage and `Covers:` docstrings |
| [run-local-demo](skills/run-local-demo/SKILL.md) | Run the demo without Azure, in-process or as local services |
| [seed-data](skills/seed-data/SKILL.md) | Change, regenerate and reload the mock data and golden numbers |
| [deploy-with-azd](skills/deploy-with-azd/SKILL.md) | Deploy, verify, update and tear down an Azure environment |
| [update-model-deployments](skills/update-model-deployments/SKILL.md) | Change the models behind the `reasoning` and `small` deployments |

Path-specific rules are in `instructions/`: Bicep and hooks, Python, specifications, and tests.

## Definition of done

1. The specification describes the behaviour, and every new or changed requirement ID is named by a test.
2. `python .github/skills/run-tests/scripts/ci_gates.py` passes; any skipped gate is named with its reason.
3. The golden numbers are unchanged, or changed on purpose together with the specification, the tests and the
   evaluation set.
4. The README and the specifications describe the change.

Commit messages have an imperative, sentence-case subject (for example "Add the permit expiry check"). Never commit
`.local/`, `.azure/`, virtual environments or the vendored copies of `shipyard_common`.
