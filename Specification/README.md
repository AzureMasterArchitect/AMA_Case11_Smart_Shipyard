# Specifications — Case 11 Smart Shipyard live demo

This folder holds the **specification set** for the deployable implementation of the Case 11 live demo ("From change order to commit"). Implementation follows these specifications (spec-driven development, CON-07): behaviour changes update the relevant specification and requirement IDs **before or together with** the code change.

The source of truth for scope is the architecture diagram `Architecture/Case11_Demo_Scenario_Azure_Architecture.drawio` (page **"Demo scenario (EN)"**).

## Document map

| # | Document | Purpose | Main audience |
|---|---|---|---|
| 01 | [01-overview-and-scope.md](01-overview-and-scope.md) | Purpose, storyline, scope, out of scope, assumptions, glossary | Everyone |
| 02 | [02-requirements.md](02-requirements.md) | Functional, non-functional, security, data and deployment requirements and constraints (`FR`, `NFR`, `SEC`, `DATA`, `DEP`, `CON`) | Everyone |
| 03 | [03-architecture.md](03-architecture.md) | Components, trust zones, runtime sequence, data flows, deployment topology, diagram traceability | Architects, all engineers |
| 04 | [04-architecture-decisions.md](04-architecture-decisions.md) | Architecture decision records (`ADR-xx`) | Architects, reviewers |
| 05 | [05-data-model-and-mock-data.md](05-data-model-and-mock-data.md) | Stores, containers, document shapes, ledger schema, search index, seed data and the **golden scenario numbers** | Agent and platform engineers |
| 06 | [06-interfaces.md](06-interfaces.md) | HTTP APIs, A2A cards and messages, MCP tools, APIM policies, event schema, configuration | All engineers |
| 07 | [07-agents.md](07-agents.md) | Agent behaviour, workflow graph, scheduling model, strategies, ranking, narration and guardrails | Agent engineers |
| 08 | [08-infrastructure.md](08-infrastructure.md) | Bicep layout, resources, SKUs, API versions, RBAC matrix, Entra applications, outputs | Infrastructure engineers |
| 09 | [09-security-and-identity.md](09-security-and-identity.md) | Identities, token flows, threat model, prompt-injection defence, secrets | Security reviewers, all engineers |
| 10 | [10-observability-and-evaluation.md](10-observability-and-evaluation.md) | Tracing, metrics, KQL, evaluation set, rehearsal | Platform engineers, presenters |
| 11 | [11-deployment.md](11-deployment.md) | Prerequisites, `azd` workflow, hooks, seeding, teardown, local run, troubleshooting | Deployers, presenters |
| 12 | [12-validation.md](12-validation.md) | Validation criteria (`VAL-*`), procedures and pass criteria | Everyone |
| 13 | [13-implementation-plan.md](13-implementation-plan.md) | Phases, work breakdown, ownership, repository layout, definition of done | Engineers, Copilot agents |

Recommended reading order: 01 → 02 → 03 → 04, then the document for your area, then 12 and 13.

## Conventions

- **Normative words**: *must* / *must not* are mandatory, *should* is recommended, *may* is optional.
- **IDs are stable.** Never renumber an ID; deprecate it instead (`~~FR-xx~~ deprecated, replaced by FR-yy`).
- **Traceability.** Every requirement maps to at least one validation criterion (`VAL-*`). Every automated test names the IDs it covers in its docstring, e.g. `"""Covers: FR-05, SEC-06 (VAL-U02)."""`. `python scripts/spec_traceability.py` reports uncovered requirements and unknown IDs.
- **Single source of contract truth.** Data contracts are Pydantic models in `src/shared/shipyard_common/contracts.py`. The specifications describe them, and the code is authoritative for field-level details. A change to a contract updates [06-interfaces.md](06-interfaces.md) in the same pull request.
- **Golden numbers.** Every demo number is produced by deterministic code (ASM-05). The expected values are listed in [05-data-model-and-mock-data.md §8](05-data-model-and-mock-data.md#8-golden-scenario-numbers) and asserted by tests. If seed data or algorithms change, update the golden table, the tests and the evaluation set together.
- **Language.** Everything is written in English (CON-01).

## Copilot assets for incremental development

The `.github` folder contains the assets that let GitHub Copilot (or a human) implement and validate the solution step by step:

| Asset | Path | Use |
|---|---|---|
| Repository instructions | `.github/copilot-instructions.md` | Always-on rules (spec-first, layout, commands) |
| Path instructions | `.github/instructions/*.instructions.md` | Rules for Bicep, Python, specifications and tests |
| Custom agents | `.github/agents/*.agent.md` | `spec-architect` (specifications), `infra-engineer` (Bicep, azd, hooks), `agent-developer` (orchestrator, agents, solver, decision core), `platform-developer` (UI, function apps, seeding, shared platform modules), `validator` (read-only validation) |
| Skills | `.github/skills/*/SKILL.md` + scripts | `run-tests` (`ci_gates.py` runs the CI gates locally), `validate-bicep`, `check-traceability`, `run-local-demo`, `seed-data`, `deploy-with-azd`, `update-model-deployments` |
| CI | `.github/workflows/ci.yml` | Lint, Bicep build, unit/integration tests, traceability |

See [13-implementation-plan.md](13-implementation-plan.md) for which agent owns which phase.
