# 03 — Architecture

This document describes the solution architecture that implements the diagram page **"Demo scenario (EN)"**. Decisions and their rationale are recorded in [04-architecture-decisions.md](04-architecture-decisions.md). Concrete Azure resources are listed in [08-infrastructure.md](08-infrastructure.md).

## 1. System context

```mermaid
flowchart LR
  presenter([Yard planner / presenter])
  safety([Safety officer])
  subgraph Enclave[Azure — client enclave RG]
    blob[(Blob Storage<br/>change orders + design extracts)]
    dca[Design-Change Impact Agent<br/>L4 · A2A server]
    encModel[Foundry Models<br/>enclave deployment]
  end
  subgraph Tower[Azure — control tower RG]
    ui[Control-tower demo UI]
    orch[Control-Tower Orchestrator<br/>+ Risk · Safety · Schedule · Negotiation agents]
    solver[Constraint solver<br/>CP-SAT]
    tools[Yard tools MCP server<br/>read-only]
    commit[Schedule Commit API<br/>+ PTW simulator writes]
    apim[API Management<br/>A2A gateway]
    cosmos[(Cosmos DB<br/>yard data, proposals, runs)]
    sql[(Azure SQL<br/>append-only ledger)]
    models[Foundry Models<br/>regional deployment]
    search[(Foundry IQ<br/>AI Search)]
  end
  subgraph Partners[Subcontractor sandbox RG]
    p[Mock subcontractor agents × 3<br/>A2A servers]
  end
  presenter -- sign-in, inject, approve --> ui
  safety -- issue permit (people only) --> ui
  ui -- start run · live events · options --> orch
  ui -- approve · planner token (OBO) --> commit
  orch -- A2A · impact delta only --> dca
  dca --> blob
  dca --> encModel
  orch -- A2A --> apim -- allow-listed WP fields --> p
  orch -- MCP · read-only --> tools
  orch --> solver
  orch --> models
  orch --> search
  orch -- proposals, runs, checkpoints --> cosmos
  tools --> cosmos
  commit --> cosmos
  commit --> sql
```

Actors:

| Actor | Authenticates as | Can do |
|---|---|---|
| Yard planner (presenter) | Entra user with app role `Planner` | Start runs, reset the demo, approve or reject options (delegated scope `Schedule.Commit`) |
| Safety officer | Entra user with app role `SafetyOfficer` | Issue hot-work permits in the PTW simulator (delegated scope `Permit.Issue`) |
| Agents | One user-assigned managed identity per agent | Read yard data, write proposals/runs (Orchestrator only), call models, tools and other agents. **No** schedule, ledger or permit writes |

## 2. Trust zones and resource groups

| Zone | Resource group (default name) | Purpose | Boundary rule |
|---|---|---|---|
| Client enclave | `rg-<env>-enclave` | Holds client-confidential change orders and design extracts and the model deployment that reads them | Only the **impact delta** (activity IDs, duration deltas, dock needs) leaves, validated against a strict schema (SEC-05). The storage has its own network security perimeter, which admits only managed identities of the subscription, and only the enclave identities have roles on it (SEC-10) |
| Control tower | `rg-<env>-tower` | The yard's agents, data, solver, APIs, UI and shared services | Agents propose; only a planner's delegated token can commit (SEC-03). Cosmos DB, SQL and Key Vault are reachable only through private endpoints in the tower network (function apps) or through the tower network security perimeter with a managed identity of the subscription (SEC-10) |
| Subcontractor sandbox | `rg-<env>-partners` | Simulates external partner agents | Only allow-listed work-package fields cross APIM (SEC-06); replies are untrusted text (SEC-07) |
| Identity plane | Microsoft Entra tenant | App registrations, app roles, scopes, managed identities | Created by Bicep (Microsoft Graph extension) |

## 3. Component catalogue

| ID | Diagram element | Implementation | Azure service | Code | azd service | Ingress | Identity | Autonomy |
|---|---|---|---|---|---|---|---|---|
| C01 | Control-tower demo UI | FastAPI backend-for-frontend + static single-page app (MSAL.js) | Container Apps (tower env) | `src/ui` | `ui` | External, HTTPS | `id-ui` (+ app registration `shipyard-ui` with a federated credential for OBO) | — |
| C02 | Control-Tower Orchestrator | Microsoft Agent Framework workflow (state graph) with checkpoints and human-in-the-loop | Container Apps (default) — Foundry hosted agent optional ([ADR-02](04-architecture-decisions.md#adr-02)) | `src/orchestrator` | `orchestrator` | Internal only, port 8088 | `id-orchestrator` | — |
| C03 | Delivery Risk Agent | Workflow executor (risk projection and ranking) | Runs inside C02 | `src/orchestrator/shipyard_orchestrator/agents/risk.py` | — | — | `id-agent-risk` | L2 |
| C04 | Skill & Safety Sequencing Agent | Workflow executor (permits, welder capacity, hot-work holds) | Runs inside C02 | `.../agents/safety.py` | — | — | `id-agent-safety` | L3 |
| C05 | Yard Schedule Agent | Workflow executor (solver request, options) | Runs inside C02 | `.../agents/schedule.py` | — | — | `id-agent-schedule` | L2 |
| C06 | Subcontractor Negotiation Agent | Workflow executor (A2A client, screening, `check_offer`) | Runs inside C02 | `.../agents/negotiation.py` | — | — | `id-agent-negotiation` | L3 |
| C07 | Design-Change Impact Agent | A2A server (a2a-sdk) that reads the change order and extracts and derives the impact delta | Container Apps (enclave env) | `src/design_change_agent` | `design-agent` | External, Entra token from `id-orchestrator` only | `id-design-agent` | L4 |
| C08 | Mock subcontractor agents × 3 | One A2A server app hosting three scripted agents (`/welding`, `/painting`, `/outfitting`) | Container Apps (partner env) | `src/partners` | `partners` | External, Entra token from APIM only | `id-partners` | SIM |
| C09 | Constraint solver | FastAPI + OR-Tools CP-SAT, three strategies | Container Apps (tower env), min 1 replica | `src/solver` | `solver` | Internal only | `id-solver` | — |
| C10 | Yard tools — MCP server | Azure Functions MCP extension, read-only tools over simulated MES, 4D planning, PTW, roster and `check_offer` | Functions Flex Consumption, always ready 1 | `src/yard_tools` | `yard-tools` | Public, Easy Auth (agent identities only) | `id-yard-tools` | SIM |
| C11 | Schedule Commit API | HTTP functions: commit, ledger read, reset, PTW permit issue | Functions Flex Consumption, always ready 1 | `src/commit_api` | `commit-api` | Public, JWT validated in code (delegated only) | `id-commit-api` | — |
| C12 | API Management — A2A gateway | One HTTP API, product and subscription key per partner; allowlist request policy; managed identity to backend; tracing | API Management Basic v2 | `infra/modules/tower/apim.bicep` | — | Public | `id-apim` (user-assigned) | — |
| C13 | Azure Cosmos DB | Synthetic yard data, proposals, runs, checkpoints | Cosmos DB for NoSQL, serverless | `src/shared/shipyard_common/store.py` | — | Private endpoint (function apps) and tower perimeter, Entra only | — | — |
| C14 | Azure SQL Database — ledger | Append-only ledger table | Azure SQL Database (Basic) | `data/sql/001_ledger.sql` | — | Private endpoint (commit API) and tower perimeter, Entra only | — | — |
| C15 | Foundry Models — regional deployment | Reasoning model + small model, guardrail policy, Prompt Shields | Foundry resource (AI Services) + project | `infra/modules/tower/foundry.bicep` | — | Public, Entra only | — | — |
| C16 | Foundry IQ (AI Search) | Index `shipyard-knowledge` (contract clauses, hot-work rules), connected to the Foundry project | Azure AI Search Basic | `infra/modules/tower/search.bicep` | — | Public, Entra only | — | — |
| C17 | Foundry Models — enclave deployment | Small model used only by C07 | Foundry resource + project (enclave RG) | `infra/modules/enclave/foundry.bicep` | — | Public, Entra only | — | — |
| C18 | Blob Storage — change orders | Containers `change-orders`, `design-extracts`, `reference` | Storage account (enclave RG) | `data/enclave` | — | Enclave perimeter, Entra only | — | SIM |
| C19 | Microsoft Entra ID + Agent ID | App registrations, app roles, scopes, managed identities (one per agent) | Entra ID (Graph Bicep extension) | `infra/modules/identity` | — | — | — | — |
| C20 | Application Insights + Log Analytics | One trace per run; rehearsal numbers | Application Insights (workspace-based) | `src/shared/shipyard_common/telemetry.py` | — | — | — | — |
| C21 | Key Vault + Container Registry | Partner subscription keys; images | Key Vault (RBAC, tower perimeter), ACR Basic | `infra/modules/tower` | — | — | — | — |
| C22 | Foundry guardrails + evaluations | RAI policy on deployments; evaluation runner over the scenario set; rehearsal script | Foundry + local runner | `evals/`, `scripts/rehearse.py` | — | — | — | — |
| C23 | — (deployment support, not drawn) | Data seeding jobs: Cosmos DB baseline, SQL ledger schema and user, enclave documents, run with the jobs' managed identities | Container Apps jobs (tower and enclave env) | `src/data_seed` | `data-seed` | None (manual trigger by the postdeploy hook) | `id-seed-tower`, `id-seed-enclave` | — |

## 4. Agent workflow (state graph)

The Orchestrator is a Microsoft Agent Framework workflow. Each node is an executor. The graph is fixed (no LLM routing), which keeps runs repeatable (ASM-05).

```mermaid
flowchart TD
  intake[intake<br/>validate RunStartRequest, load planning data] --> impact[impact<br/>A2A → Design-Change Impact Agent]
  impact --> risk0[risk_initial<br/>Delivery Risk: days at risk, exposure, hull red]
  risk0 -- days at risk = 0 --> done0[finalize: no recovery needed]
  risk0 -- days at risk > 0 --> fan{fan-out}
  fan --> neg[negotiation<br/>A2A via APIM, screen, check_offer]
  fan --> saf[safety<br/>permits, roster, hot-work holds]
  neg --> join{fan-in}
  saf --> join
  join --> sched[schedule<br/>solver: three strategies]
  sched --> rank[risk_rank<br/>rank, evidence, narration, persist proposal]
  rank --> gate[planner_gate<br/>request_info → checkpoint]
  gate -- decision --> fin[finalize<br/>verify commit, hull status, summary]
```

Details of each executor, including inputs, outputs, tools and failure handling, are in [07-agents.md](07-agents.md).

## 5. Runtime sequence (CO-117)

```mermaid
sequenceDiagram
  autonumber
  actor P as Planner
  participant UI as UI (BFF+SPA)
  participant O as Orchestrator
  participant D as Design-Change Agent (enclave)
  participant G as APIM
  participant S as Partners A/B/C
  participant T as Yard tools (MCP)
  participant V as Solver
  participant C as Commit API
  participant DB as Cosmos DB
  participant L as SQL ledger
  P->>UI: Inject CO-117
  UI->>O: POST /runs
  O-->>UI: SSE run.started, stage change_lands
  O->>D: A2A SendMessage(ImpactRequest) [MI token]
  D-->>O: ImpactDelta (A01 +7, A05 +3, A10 +8)
  O-->>UI: risk.updated (11 days, USD 7.7M–15.4M, red)
  par negotiation
    O->>G: A2A SendMessage(WorkPackageRequest) ×3 [subscription key]
    G->>S: allow-listed fields only [APIM MI token]
    S-->>O: PartnerOffer A accept · B counter · C premium + injected text
    O->>T: check_offer ×3
    O-->>UI: guardrail.flagged, offer.rejected (SUB-C)
  and safety
    O->>T: get_permits, get_welder_roster
    O-->>UI: hold.applied (A05 hot work from 2026-11-28)
  end
  O->>V: POST /solve (3 strategies)
  V-->>O: 3 options
  O->>DB: upsert proposal
  O-->>UI: options.ready, decision.requested
  P->>UI: Approve OPT-1
  UI->>C: POST /api/commit [planner token via OBO]
  C->>DB: update activities, new schedule version, proposal COMMITTED
  C->>L: PROPOSAL, APPROVAL, COMMIT (one transaction)
  C-->>UI: CommitResponse (ledger rows)
  UI->>O: POST /runs/{id}/decision
  O->>DB: verify commit
  O-->>UI: commit.completed, run.completed (hull amber)
```

Stage time budget (NFR-01, Azure, p95): change lands ≤ 20 s · agents replan ≤ 50 s · ranked recovery ≤ 35 s · commit ≤ 15 s.

## 6. Data flows across boundaries

| # | Flow | From → to | Protocol | Authentication | Payload | Guard |
|---|---|---|---|---|---|---|
| F1 | Start run, events | SPA → BFF → Orchestrator | HTTPS JSON, SSE | User token (UI audience) at BFF; internal ingress to Orchestrator | `RunStartRequest`, `ActivityEvent` | Planner role at BFF |
| F2 | Impact analysis | Orchestrator → Design-Change Agent | A2A 1.0 JSON-RPC over HTTPS | `id-orchestrator` token, audience `shipyard-enclave`, app role `Impact.Read` | `ImpactRequest` → `ImpactDelta` | Schema with `extra="forbid"` on both sides (SEC-05) |
| F3 | Enclave reads | Design-Change Agent → Blob, enclave model | HTTPS | `id-design-agent` | Change order, extracts | Enclave RBAC only |
| F4 | Negotiation | Orchestrator → APIM → partner | A2A 1.0 JSON-RPC | Subscription key per partner (from Key Vault); APIM managed identity token to the partner app | `WorkPackageRequest` → `PartnerOffer` | APIM allowlist policy (SEC-06); screening + `check_offer` (SEC-07) |
| F5 | Tool reads | Orchestrator agents → Yard tools | MCP (streamable HTTP) | Agent managed identity token, Easy Auth | Tool arguments/results | Read-only tools (SEC-08) |
| F6 | Solve | Orchestrator → Solver | HTTPS JSON | Internal ingress | `SolverRequest` → `SolverResponse` | Schema validation, deterministic parameters |
| F7 | Knowledge | Agents → AI Search | HTTPS | Agent managed identity | Clause and rule text | Read-only role |
| F8 | Models | Agents → Foundry Models | HTTPS | Agent managed identity | Prompts with **numbers from code** and screened text only | Guardrail policy (SEC-07) |
| F9 | Proposal | Orchestrator → Cosmos DB | HTTPS | `id-orchestrator` (write on `proposals`, `runs`, `checkpoints` only) | `Proposal` | SEC-02 |
| F10 | Commit | SPA → BFF → Commit API | HTTPS JSON | Planner token obtained by OBO (`Schedule.Commit` + `Planner`) | `CommitRequest` → `CommitResponse` | Delegated-only validation in code (SEC-03) |
| F11 | Ledger | Commit API → SQL | TDS | `id-commit-api` (insert/select on the ledger table only) | `LedgerRow` | Append-only ledger table (DATA-03) |
| F12 | Permit issue | SPA → BFF → Commit API (PTW simulator) | HTTPS JSON | Safety officer token obtained by OBO (`Permit.Issue` + `SafetyOfficer`) | `PermitIssueRequest` | Agents cannot obtain this scope (SEC-04) |
| F13 | Seeding (deployment only) | postdeploy hook → seeding jobs → Cosmos DB, SQL, enclave Blob | ARM job start; HTTPS and TDS through the network security perimeters | Deployer (ARM); `id-seed-tower`, `id-seed-enclave` | Seed data, ledger DDL; enclave documents per execution | Only the jobs' managed identities reach the data (SEC-10); enclave documents never enter an image (SEC-05) |

## 7. Deployment topology

```mermaid
flowchart LR
  subgraph sub[Subscription — one region]
    subgraph rgT[rg-env-tower]
      envT[Container Apps env: tower<br/>ui · orchestrator · solver · seeding job]
      subgraph vnetT[vnet-tower]
        funcs[Function apps Flex: yard-tools · commit-api<br/>VNet integration]
        peT[Private endpoints: Cosmos DB · SQL · Functions storage]
      end
      subgraph nspT[nsp-tower perimeter]
        data[Cosmos DB serverless · SQL Basic · Key Vault]
      end
      fst[Functions storage<br/>no public endpoint]
      apim[APIM Basic v2]
      ai[Foundry resource + project: reasoning + small model · AI Search Basic]
      shared[ACR · Log Analytics · App Insights · managed identities]
    end
    subgraph rgE[rg-env-enclave]
      envE[Container Apps env: enclave<br/>design-agent · seeding job]
      subgraph nspE[nsp-enclave perimeter]
        st[Storage: change orders]
      end
      aiE[Foundry resource + project: small model]
    end
    subgraph rgP[rg-env-partners]
      envP[Container Apps env: partners<br/>partners]
    end
  end
  funcs --> peT
  peT --> data
  peT --> fst
  envT -->|managed identity| data
  envE -->|managed identity| st
```

- One Azure Container Registry (tower) serves all three Container Apps environments. Every Container App and job pulls with its own managed identity (`AcrPull`).
- Each Container Apps environment sends logs to the shared Log Analytics workspace. Each app exports traces to the shared Application Insights.
- Cosmos DB, SQL, Key Vault and both storage accounts have no open public endpoint (SEC-10, [ADR-16](04-architecture-decisions.md#adr-16)). The function apps (VNet integration) reach the Functions storage, Cosmos DB and SQL through private endpoints in `vnet-tower`. The tower apps and the tower seeding job reach Cosmos DB, SQL and Key Vault through the network security perimeter `nsp-tower`; the design agent and the enclave seeding job reach the enclave storage through `nsp-enclave`. Both perimeters admit only managed identities of the subscription.
- The Container Apps environments join no network, so the deployment creates no public IP address.
- The other endpoints are public with authentication on every caller (ASM-04). Solver and Orchestrator use internal ingress, so they are reachable only from apps in the tower environment (SEC-09).
- The `data-seed` postdeploy hook starts one execution of each seeding job, which seeds the data with the job's managed identity (F13, [08 §3.11](08-infrastructure.md#311-data-seeding-jobs)).

## 8. Local topology (offline mode)

The same code runs without Azure (NFR-07):

| Switch | Value | Effect |
|---|---|---|
| `LLM_MODE` | `offline` (default) | Template narration, heuristic prompt-injection screening, no model calls |
| `DATA_BACKEND` | `local` (default) | JSON documents under `.local/state`, SQLite ledger under `.local/state/ledger.db`, knowledge from `data/knowledge`, enclave files from `data/enclave` |
| `AUTH_MODE` | `dev` (only allowed with `DATA_BACKEND=local`) | A fixed developer principal with both app roles; no Entra tokens |

Two local run styles exist:

1. **In-process** (`python scripts/run_local.py --change-order CO-117`): one process wires all components through in-process adapters (A2A and HTTP calls are replaced by direct calls with the same contracts). Used by integration tests (VAL-I01) and as the rehearsal fallback.
2. **Multi-process** (`python scripts/run_local.py --serve`): starts every service on localhost ports (UI 8000, orchestrator 8088, design agent 8081, partners 8082, solver 8083, yard tools 8084, commit API 8085) with real HTTP, A2A and SSE. Used to demo the UI locally.

## 9. Diagram traceability

| Diagram element or note | Implemented by |
|---|---|
| Timeline strip 1–4 (change lands … planner commits) | Event `stage` values `change_lands`, `agents_replan`, `ranked_recovery`, `planner_commits` (06 §6) |
| "Only the impact delta leaves" | C07 output schema, F2 guard, SEC-05 |
| "Hosted agent · Agent Framework workflow · checkpoints in the hosted-agent state store" | C02 (ADR-02: Container Apps default with Cosmos DB checkpoints; hosted agent optional) |
| "Runs negotiation and safety in parallel, waits for the planner's decision" | Fan-out/fan-in and `request_info` (07 §2) |
| "Foundry Models — regional deployment: reasoning + small model" | C15 (`reasoning` and `small` deployments) |
| "API Management — Basic v2 · one A2A API per partner · request policy · per-partner keys · A2A traces" | C12 (ADR-05) |
| "Schedule Commit API (Functions): only a planner's delegated token" | C11, SEC-03 |
| "Yard tools — MCP server (Functions): read-only tools … check_offer: the contract envelope as code" | C10, 06 §5 |
| "Mock subcontractor agents × 3 — scripted replies" | C08, FR-06 |
| "approve · planner's token (OBO)" | F10 (ADR-07) |
| "issues permits in PTW (sim) — people only" | F12, SEC-04 |
| "Microsoft Entra ID + Agent ID: one identity per agent" | C19, 09 §2 |
| "Application Insights: one trace per run; rehearsal numbers" | C20, 10 |
| "Foundry guardrails + evaluations" | C15 guardrail policy, C22 |
| "Key Vault + Container Registry" | C21 |
| "Warm up first … min 1 replica, always-ready Functions" | NFR-04, presenter panel warm-up action (06 §3) |
| "Simulated, or left out" | 01 §4 out of scope |
