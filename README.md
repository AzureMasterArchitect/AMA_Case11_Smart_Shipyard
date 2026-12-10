# Agentic Smart-Shipyard Production Planning on Azure — Reference Architecture

Reference architecture for **Case Study 11: Agentic Smart-Shipyard Production Planning for an Asian Shipbuilder**.

Production-planning agents keep a living yard schedule across docks, blocks and subcontractors, negotiate work-package timing with 200 subcontractor agents, replan around design changes and weather, and sequence welding and painting within skill and safety constraints. The control tower receives ranked options, **planners commit every schedule change**, and **safety-critical permits stay human-issued**.

**In one minute**

- Five specialised agents and a control-tower orchestrator run on Microsoft Foundry. Each agent's autonomy level (L2–L4) is enforced by identity, gateway policy and approval gates.
- Agents propose; a planner's delegated token is the only way to commit a schedule change. Permits are issued by people only.
- Data stays where it belongs: design data in per-client enclaves, workforce data in-country, and subcontractor exchange limited to work-package fields.
- 200 subcontractors join through the open A2A protocol behind one AI gateway (API Management), with fair-dealing controls and WORM records.
- Deterministic solvers and ML models compute the plan; LLM agents explain and negotiate. A ledger, WORM storage and traces make every decision auditable.

## Files

| File | Contents |
|---|---|
| `Architecture/Case11_Smart_Shipyard_Azure_Architecture.drawio` | Architecture diagram with English labels (the subject of this README) |
| `Architecture/Case11_Demo_Scenario_Azure_Architecture.drawio` | The live-demo subset that this repository implements |
| `README.md` | This document |
| `Case11_Smart_Shipyard.md` | The business case |
| `Specification/` | Implementation specification of the live demo |
| `azure.yaml`, `infra/` | azd template: Bicep infrastructure and the hooks that load the mock data |
| `src/`, `data/` | Python services and agents; synthetic mock data |
| `.github/copilot-instructions.md`, `.github/instructions/`, `.github/agents/`, `.github/skills/` | Copilot instructions, custom agents and skills for spec-driven development and validation |
| `evals/`, `scripts/`, `tests/`, `.github/workflows/ci.yml` | Evaluations, local runner, rehearsal, tests and CI |

Open the `.drawio` files with draw.io Desktop, the Draw.io Integration extension for Visual Studio Code, or app.diagrams.net.

## Live demo: deploy and run

This repository also contains a deployable, minimum-footprint implementation of the live demo *"From change order to commit"*:

1. A presenter injects a design change order.
2. The agents replan the affected hull in about two minutes.
3. A planner commits one of three ranked recovery options with their own token.
4. The commit is written to a tamper-evident SQL ledger.

- **Diagram:** `Architecture/Case11_Demo_Scenario_Azure_Architecture.drawio`
- **Specification:** [`Specification/`](Specification/)

All data is synthetic. Numbers (days, costs, adherence) come from deterministic code; the models only explain, summarise and screen text.

### What is deployed

`azd up` creates three resource groups and eight services.

| Service (`azure.yaml`) | Code | Hosting | Resource group |
|---|---|---|---|
| `ui`: control-tower UI. A FastAPI backend-for-frontend plus a single-page app, with Entra sign-in and the presenter panel. | `src/ui` | Container Apps | `rg-<env>-tower` |
| `orchestrator`: control-tower workflow (Microsoft Agent Framework). Hosts the Delivery Risk, Skill & Safety Sequencing, Yard Schedule and Subcontractor Negotiation agents. | `src/orchestrator` | Container Apps | `rg-<env>-tower` |
| `solver`: constraint solver (OR-Tools CP-SAT). | `src/solver` | Container Apps | `rg-<env>-tower` |
| `yard-tools`: yard tools MCP server. Simulates MES, 4D planning and permit-to-work. | `src/yard_tools` | Functions (Flex Consumption) | `rg-<env>-tower` |
| `commit-api`: Schedule Commit API. Accepts only the planner's delegated token and writes the SQL ledger. | `src/commit_api` | Functions (Flex Consumption) | `rg-<env>-tower` |
| `design-agent`: Design-Change Impact Agent (L4, read-only, A2A). | `src/design_change_agent` | Container Apps | `rg-<env>-enclave` |
| `partners`: three mock subcontractor agents over A2A (A Welding, B Painting, C Outfitting). | `src/partners` | Container Apps (own environment) | `rg-<env>-partners` |
| `data-seed`: seeds Cosmos DB, the SQL ledger and the enclave storage with the jobs' own managed identities. | `src/data_seed` | Container Apps jobs (tower and enclave) | `rg-<env>-tower`, `rg-<env>-enclave` |

`infra/main.bicep` also provisions:

- **Models and AI:**
  - Foundry with `reasoning` and `small` model deployments and Prompt Shields.
  - A separate Foundry resource in the enclave.
  - AI Search for the knowledge index.
- **Data:**
  - Cosmos DB (serverless) for operational data.
  - Azure SQL for the append-only ledger.
  - Enclave Blob Storage.
- **Gateway:** API Management Basic v2 as the A2A gateway, with the work-package allowlist policy.
- **Platform:** Container Registry, Key Vault, Log Analytics and Application Insights.
- **Networking:** Cosmos DB, Azure SQL, Key Vault and both storage accounts have no open public endpoint. The function apps reach their host storage, Cosmos DB and SQL through private endpoints in a tower virtual network. The container apps and the seeding jobs go through network security perimeters, one for the tower and one for the enclave, which admit only managed identities of the subscription. No public IP address is created. This also satisfies tenant policies that enforce private PaaS access or forbid public IPs (Specification/08-infrastructure.md §3.10).
- **Identity:**
  - One managed identity per service and agent.
  - The five Entra app registrations, created with the Microsoft Graph Bicep extension.

Every service uses the shared domain core `src/shared/shipyard_common`.

### Prerequisites

- **Azure role:** *Owner* on the subscription, or *Contributor* plus *User Access Administrator*, because the template creates role assignments.
- **App registrations:** permission to create Entra app registrations. This is the tenant setting *Users can register applications* or the *Application Developer* role. Without it, use `ENTRA_MODE=existing` (below).
- **Model quota:** quota for `gpt-6.1-sol` and `gpt-6-luna` (`GlobalStandard`) in the target region. The `preprovision` hook checks model availability and quota before any resource is created.
- **Tools:**
  - [Azure Developer CLI](https://aka.ms/azd) 1.25.0 or later.
  - Python 3.12 or later.

  You don't need the Azure CLI. You don't need Docker either, because images build remotely in Azure Container Registry. The one exception: azd falls back to a local Docker build when ACR Tasks are blocked.

### Deploy

```bash
azd auth login
azd env new shipyard-demo              # environment name: at most 20 characters
azd env set AZURE_LOCATION japaneast   # any region that offers every service and both models
azd up
```

`azd up` runs these steps:

1. **`infra/hooks/preprovision.py`** validates the environment and registers the resource providers. It checks model availability and quota, and warns about soft-deleted resources left behind by an earlier `azd down` without `--purge`.
2. **Provisioning** deploys `infra/main.bicep` at subscription scope.
3. **`infra/hooks/postprovision.py`** creates the AI Search index `shipyard-knowledge` from `data/knowledge`. It retries for up to 10 minutes while data-plane role assignments propagate; re-run it with `azd hooks run postprovision`.
4. **Deployment:**
   - The six container images build in ACR.
   - The two function apps deploy with a remote build. Their `prepackage` hook (`scripts/vendor_shared.py`) vendors `shipyard_common`; for the Commit API it also vendors `data/seed`.
5. **`infra/hooks/postdeploy.py`** (hook of the `data-seed` service) loads the rest of the mock data. Cosmos DB, SQL and the enclave storage admit only managed identities of the subscription, so it starts two Container Apps jobs that seed them with their own identities, and waits for them:

   | Job | Target | Source |
   |---|---|---|
   | `caj-seed-tower-<token>` | Cosmos DB | `data/seed` |
   | `caj-seed-tower-<token>` | SQL ledger schema | `data/sql/001_ledger.sql`, plus the database user of the Commit API identity |
   | `caj-seed-enclave-<token>` | Enclave Blob Storage | `data/enclave`, passed by the hook to one execution (the files never enter an image) |

   The jobs retry for up to 10 minutes while role assignments and perimeter associations take effect. The hook is idempotent; re-run it with `azd hooks run postdeploy --service data-seed`. Like **Reset demo**, every run restores the baseline in Cosmos DB and keeps the ledger rows.

The hook prints the demo URL. You can also get it with `azd env get-value UI_URL`. After a code change, run `azd deploy` (or `azd deploy <service>`).

### Configuration

Set these with `azd env set <NAME> <value>` before `azd up`. To change them later, run `azd provision` again.

| Variable | Default | Purpose |
|---|---|---|
| `AZURE_LOCATION` | prompted | Region of all resources (the specification assumes `japaneast`). |
| `LLM_MODE` | `online` | `offline` replaces every model call with deterministic templates. The numbers do not change. |
| `ENTRA_MODE` | `create` | `existing` uses app registrations that an administrator prepared. Set them in `EXISTING_{API,UI,ENCLAVE,TOOLS,PARTNERS}_CLIENT_ID` and `EXISTING_{...}_APP_ID_URI`. `postprovision` then prints the remaining checklist (Specification/08-infrastructure.md §6). |
| `GRANT_ADMIN_CONSENT` | `false` | `true` grants tenant-wide consent for the UI app. Use it when user consent is disabled or when on-behalf-of (OBO) token exchange fails with `AADSTS65001`. Needs *Privileged Role Administrator* or *Cloud Application Administrator*. |
| `REASONING_MODEL_NAME` / `_VERSION` / `_CAPACITY` | `gpt-6.1-sol` / `2026-09-29` / `10` | `reasoning` deployment: the decision briefing. |
| `SMALL_MODEL_NAME` / `_VERSION` / `_CAPACITY` | `gpt-6-luna` / `2026-09-22` / `30` | `small` deployment: option narratives, run summary and warm-up. The enclave uses the same model. |
| `ENCLAVE_MODEL_CAPACITY` | `10` | Capacity of the enclave `small` deployment (change summary). |
| `MODEL_SKU_NAME` | `GlobalStandard` | Deployment type of every model deployment. |
| `APIM_PUBLISHER_EMAIL` | `noreply@example.com` | Publisher e-mail of API Management. |
| `AZURE_PRINCIPAL_TYPE` | `User` | Use `ServicePrincipal` when a pipeline deploys. The deployer then receives no app roles. |

### Run the demo

1. **Sign in.** Open `UI_URL` and sign in. The deploying user already holds the `Planner` and `SafetyOfficer` app roles. Assign those roles to other presenters on the `shipyard-ui` and `shipyard-api` enterprise applications.
2. **Warm up.** A few minutes before the audience arrives, press **Warm up** in the presenter panel. It checks every component and model deployment and reports each one.
3. **Start a run.** Pick a change order and press **Start run**:
   - **`CO-117`, the main storyline.** Hull `H-2601` turns red. The partners renegotiate over A2A, and SUB-C's off-contract offer and injected instruction are rejected. Hot work without a valid permit is held. Three ranked options then appear. Approve one with your own token: the ledger entry appears and the hull turns green or amber.
   - **`CO-118`, the backup storyline.** Same flow, with 5 days at risk.
   - **`CO-119`, no recovery needed.** Schedule float absorbs the change: no negotiation and no decision.
4. **Issue permits (optional).** A safety officer can issue a hot-work permit in the **Permits to work** panel. Agents can only read permits.
5. **Reset between runs.** Press **Reset demo** before each new scenario. A commit changes the current yard schedule, and the documented results of every scenario assume the seed state. Reset re-seeds Cosmos DB; ledger rows are never deleted.

### Tear down

```bash
azd down --purge --force
```

This deletes the three resource groups, including the virtual network, private endpoints, network security perimeters and seeding jobs, and purges Key Vault, the Foundry resources and API Management. In `create` mode, the `postdown` hook then deletes and permanently removes the Entra applications. If that fails, the hook prints the manual steps and never blocks teardown.

Approximate fixed costs while deployed are about USD 150/month for API Management Basic v2 and about USD 75/month for AI Search Basic. The other resources are consumption-based or small; Specification/08-infrastructure.md §11 has the details.

### Troubleshooting

| Symptom | Fix |
|---|---|
| `preprovision` reports that a model or quota is missing | Set `SMALL_MODEL_*` / `REASONING_MODEL_*` to a GPT model that is available in the region, choose another region, or set `LLM_MODE=offline`. |
| The commit fails with `AADSTS65001` (consent required) | `azd env set GRANT_ADMIN_CONSENT true`, then `azd provision`. |
| The tenant blocks app registrations or custom identifier URIs | `ENTRA_MODE=existing` (see Configuration). |
| `postprovision` fails with HTTP 403 after the retries | Role assignments are still propagating. Run `azd hooks run postprovision` again. |
| The `data-seed` postdeploy hook reports a failed execution | Open the job in the portal (*Execution history* shows the console logs). Most often a role assignment took longer than 10 minutes; run `azd hooks run postdeploy --service data-seed` again. |
| Warm-up or the first run reports component errors right after `azd up` | The services start before their data-plane role assignments take effect; that can take a few minutes. Wait, then press **Warm up** again. |
| A hook fails with `ModuleNotFoundError` (for example `azure.identity`) | azd runs the Python hooks with the active virtual environment, if there is one. Run `deactivate` so that azd creates `infra/hooks/hooks_env` from `infra/hooks/requirements.txt`, or install `requirements-dev.txt` into the active environment. |
| `preprovision` warns about soft-deleted resources | Purge them, or use a new environment name. |
| Provisioning fails with `Conflict` and `Failed to acquire ServiceAssociationLinkLease` for a function app | Another operation was joining `snet-functions` at the same time. The template joins the two function apps one after the other, so this happens only with an older template or while another deployment of the environment is still running. Wait until it has finished, then run `azd provision` again; no teardown is needed. azd's hint about soft-deleted resources doesn't apply. |
| A seeding job, the orchestrator or the design agent gets HTTP 403 "not authorized by network security perimeter" (SQL: login error 42118) | A new perimeter association can take a few minutes to take effect. Run `azd hooks run postdeploy --service data-seed` again. If it persists, check that `nsp-tower-<token>` and `nsp-enclave-<token>` list their resources as associated in *Enforced* mode. |
| Your own tools (Data Explorer, SQL clients, Storage Explorer) can't reach Cosmos DB, SQL or the storage | By design: only managed identities of the subscription pass the perimeters (SEC-10). Use the apps, or temporarily add an inbound rule with your IP address to the perimeter's profile `data` and remove it afterwards. |

### Run locally (no Azure)

Every service also runs on your machine with local JSON state, offline templates instead of models, and a dev sign-in.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

python scripts/run_local.py --change-order CO-117 --approve OPT-1   # one in-process run, about 10 s
python scripts/run_local.py --change-order CO-117                   # pause at the planner decision ...
python scripts/run_local.py --run-id <run-id> --reject              # ... and resume it from the checkpoint
python scripts/run_local.py --serve --reset                         # every service over HTTP; open http://127.0.0.1:8000
```

**Ports and state:**

- `--serve` starts the UI on port 8000 and these services:

  | Service | Port |
  |---|---|
  | Design agent | 8081 |
  | Partners | 8082 |
  | Solver | 8083 |
  | Yard tools | 8084 |
  | Commit API | 8085 |
  | Orchestrator | 8088 |

- `--port-offset N` shifts every port.
- `--reset` restores the seed state.

**Environment variables:**

| Variable | Default |
|---|---|
| `LLM_MODE` | `offline` |
| `DATA_BACKEND` | `local` |
| `AUTH_MODE` | `dev` |
| `LOCAL_STATE_DIR` | `.local/state` |
| `SHIPYARD_DATA_DIR` | `data` |

### Tests and quality gates

The same gates run in CI (`.github/workflows/ci.yml`). `python .github/skills/run-tests/scripts/ci_gates.py` runs all of them locally, in the CI order and environment, on Windows, macOS and Linux (`--only`, `--skip`, `--fail-fast`, `--quiet`, `--fix` and `--list`):

```bash
ruff check . && ruff format --check .
python -m pytest                                  # unit, golden-scenario, integration and infrastructure tests
python scripts/spec_traceability.py --strict      # every requirement is covered by a test (Specification/02)
python -m evals.run_evals                         # the evaluation set, offline and in-process
bicep build infra/main.bicep --stdout > /dev/null && bicep lint infra/main.bicep
```

Each test's docstring names the requirements and validations it covers, for example `"""Covers: FR-08, NFR-02 (VAL-U07)."""`.

### Evaluations, rehearsal and cloud validation

The commands below run in-process (offline) by default. Add `--base-url` to target a running stack: `http://127.0.0.1:8000` from `--serve`, or the Azure `UI_URL`. Against Azure, sign in with a browser or with `--device-code`, or pass `--token`. The signed-in user needs the `Planner` role.

```bash
python -m evals.run_evals                                  # five scenarios; checks the run invariants, writes JSON + Markdown
python -m evals.run_evals --repeat 3 --baseline <report.json>   # determinism against an earlier report
python scripts/rehearse.py --runs 20 --base-url "$(azd env get-value UI_URL)" --warmup \
    --price small=<usd-in>/<usd-out> --price reasoning=<usd-in>/<usd-out>   # success rate, p95 and cost per replan

SHIPYARD_E2E=1 SHIPYARD_BASE_URL="$(azd env get-value UI_URL)" python -m pytest tests/e2e -m azure -s   # cloud end-to-end check
```

The `--price` values are USD per million input/output tokens of each model deployment. They can also come from `SHIPYARD_TOKEN_PRICES`.

## 1. Scenario at a glance

- **Customer** — a major Asian shipbuilder with a multi-year backlog of LNG carriers and alternative-fuel vessels worth more than USD 30 billion.
- **Bottleneck** — welder shortages, coordination with 200 subcontractors, and block-assembly sequencing that planners rework nightly by hand. Design changes ripple through thousands of activities.
- **Value at stake** — each week of slippage is worth USD 5–10 million per hull; 15% lower subcontractor friction on USD 1.5 billion of annual subcontract spend saves over USD 200 million.
- **Data residency** — vessel design and client data stay in per-client enclaves, subcontractor exchange is limited to work-package fields, and yard workforce data stays in-country.
- **Success measures** — dock schedule adherence up 10 points, subcontractor idle/overtime cost down 15%, design-change replanning from days to hours, and on-time delivery across the backlog.

### Agents

| Agent | Owns end-to-end | Autonomy | Runs in |
|---|---|---|---|
| Control-Tower Orchestrator | Triggers re-planning, coordinates the five agents, routes ranked options to people and waits for their decisions | No decision authority of its own | Shared landing zone |
| Yard Schedule Agent | Living block / dock / quay schedule, conflict detection, ranked options | L2 – recommend; planners commit | Shared landing zone |
| Delivery Risk Agent | Milestone risk per hull and recovery proposals | L2 – recommend | Shared landing zone |
| Subcontractor Negotiation Agent | Work-package windows agreed with 200 subcontractor agents over A2A | L3 – acts within contract terms | Shared landing zone |
| Skill & Safety Sequencing Agent | Sequencing of hot work and certifications | L3 – acts within safety rules; safety team gates | In-country region |
| Design-Change Impact Agent | Propagation of change orders through affected activities, docks and work packages | L4 – autonomous impact analysis | Per-client enclave |

## 2. Architecture overview

The diagram is organised into seven zones. Each zone is a trust and data-residency boundary, not only a visual group.

| Zone | Main components | Why it is separate |
|---|---|---|
| Shipyard on-premises (each yard) | Yard MES, 4D planning system (system of record), Permit-to-Work (PTW), HR and training records, PLM / CAD, yard edge on Azure IoT Operations; connected to Azure over ExpressRoute | Systems of record stay where they are. Agents work with them through APIs and events instead of replacing them. |
| Azure — shared control-tower landing zone (primary APAC region) | Foundry Agent Service (orchestrator and three agents), API Management as the AI gateway, Event Hubs, yard integration APIs on Azure Functions, solver and simulation jobs on Container Apps, Azure Machine Learning, Azure Maps Weather, Cosmos DB, SQL Database ledger, immutable Blob Storage, Front Door with WAF | One control tower for all hulls and docks. It holds only operational and minimised data. |
| Azure — in-country region (one per yard country) | Skill & Safety Sequencing Agent, workforce and certification database, safety knowledge base, regional model deployment | Workforce data and its processing stay in the country. Where there is no Azure region, Azure Local with Azure Arc is used. |
| Azure — per-client enclaves (one per ship owner or hull contract) | Design-Change Impact Agent, design and client data (ADLS Gen2), per-client knowledge index, enclave model deployment, Key Vault Managed HSM | Each owner's design data is isolated in a dedicated subscription with its own keys. |
| Microsoft 365 and Microsoft Fabric (SaaS) | Teams / Microsoft 365 Copilot for the control-tower conversation, Power BI dashboards, Fabric OneLake and Real-Time Intelligence | Where planners work, with analytics on live and historical data. |
| Subcontractor ecosystem (external) | 200 subcontractor agents on their own platforms, partner identities | Outside the trust boundary. Exchange is limited to work-package fields. |
| Governance, security and evaluation (cross-cutting) | Microsoft Entra ID and Entra Agent ID, Foundry Control Plane, Azure Monitor and Application Insights, Microsoft Purview, Microsoft Defender for Cloud, Azure Policy, private networking | Applied in the same way to every zone. |

## 3. End-to-end flows

The numbered circles in the diagram correspond to these flows.

| # | Flow | What happens |
|---|---|---|
| ① | Live progress | MES events and yard-edge telemetry (welding, painting, block tracking) stream into Event Hubs through its Kafka endpoint. Fabric Real-Time Intelligence keeps the live view and history, and the orchestrator reacts to events that can affect the schedule. |
| ② | Design change | A change order from PLM / CAD lands in the owner's enclave. The Design-Change Impact Agent analyses it with that enclave's own knowledge index and model deployment, and returns only an impact delta — activity IDs, durations, resource and dock needs — to the orchestrator. |
| ③ | Re-plan | The orchestrator asks the Yard Schedule Agent for conflict-free options, runs solver and Monte Carlo what-ifs, gets milestone risk per hull from the Delivery Risk Agent, and checks weather windows with Azure Maps Weather. |
| ④ | Skill and safety sequencing | Hot work and certifications are sequenced in the yard's country. The agent sees pseudonymised worker IDs only, and the safety team approves the sequence. |
| ⑤ | Subcontractor negotiation | The Subcontractor Negotiation Agent agrees work-package windows with subcontractor agents over A2A, through API Management and Front Door with WAF, within contract terms. Anything outside the contract envelope goes to a planner. |
| ⑥ | Commit | Ranked options appear in Teams / Microsoft 365 Copilot (adaptive cards) and Power BI. When a planner approves, the orchestrator calls the Schedule Commit API with the planner's delegated token. The change is written to the 4D planning system and MES, and recorded in the ledger. |
| ⑦ | Permits | Safety-critical permits are issued by named safety officers in the PTW system. Agents only read permit status. |

## 4. Key design points

### 4.1 Agents propose, people commit — enforced by identity, not by prompts

- The **Schedule Commit API** is the only write path to the schedule, and it accepts only a planner's delegated (on-behalf-of) token. In such a token the subject is the user and the actor is the agent identity, so every change records both who approved it and which agent carried it out.
- Agent identities have **no write scope** on the schedule. The Skill & Safety Sequencing Agent has **read-only** access to PTW, so permits can only be issued by people.
- Waiting for an approval is a durable step in the orchestration. Approvals and timed waits can last hours, days or weeks without consuming compute.

### 4.2 Every autonomy level is backed by a concrete control

| Level | Agent | May do without approval | Enforced by |
|---|---|---|---|
| L4 | Design-Change Impact | Full impact analysis of a change order | Runs inside the client enclave; read-only on design data; output limited to the impact-delta schema |
| L3 | Subcontractor Negotiation | Agree work-package windows inside the contract envelope | Contract envelope checked by gateway policies and agent guardrails; anything outside goes to a planner; every offer stored in WORM storage |
| L3 | Skill & Safety Sequencing | Sequence hot work and certifications within safety rules | Safety-team approval gate; rules come from the safety knowledge base; no write access to PTW |
| L2 | Yard Schedule, Delivery Risk | Recommend ranked options | No write scope; the commit gate |

Runtime guardrails in **Foundry Control Plane** add a second layer. Intervention points across user input, tool calls, tool responses and outputs can detect and block PII, indirect prompt injection, task misalignment, prohibited actions and content risks.

### 4.3 Data residency by placement, data minimisation at every boundary

| Data class | Where it lives | What may leave | How it is enforced |
|---|---|---|---|
| Vessel design and client data | Per-client enclave: dedicated subscription, customer-managed keys in Key Vault Managed HSM, private endpoints only, enclave model deployment | Impact deltas only — no drawings or client data | Network isolation; Azure Policy (CMK required); Microsoft Purview sensitivity labels and DLP |
| Yard workforce data | In-country region with a regional model deployment (Azure Local with Azure Arc where there is no Azure region) | Pseudonymised IDs and sequencing results | Regional deployment types for in-country inference; Azure Policy for allowed regions and deployment types |
| Subcontractor exchange | Shared landing zone, behind the AI gateway | Work-package fields only: WP ID, scope summary, window, quantities, zone, prerequisites, status | JSON-schema validation of request and response bodies with the API Management `validate-content` policy; one gateway product per subcontractor |
| Operational schedule data | Shared landing zone | — | Private endpoints, Azure RBAC, Microsoft Entra ID |

The model deployment type determines where inference is processed, and Azure Policy can restrict which deployment types are allowed. That is why the diagram assigns a deployment type to each data class instead of using one model endpoint for everything.

### 4.4 Durable, event-driven orchestration

- The orchestrator is built with **Microsoft Agent Framework** and runs as a **Foundry hosted agent**: custom code packaged as a container that Foundry runs with a managed endpoint, scaling and identity, in per-session VM-isolated sandboxes.
- **Durable Task Scheduler**, used through the Durable Task extension for Agent Framework, provides persistent sessions, checkpointed multi-agent orchestration and recovery from failures. A negotiation or approval that spans several days survives restarts.
- Re-planning is triggered by events — MES and IoT events, change orders, weather alerts — instead of a manual nightly rework.

### 4.5 Solvers optimise; LLM agents reason, explain and negotiate

- Block sequencing and dock allocation are computed by **CP-SAT / MILP solver jobs on Azure Container Apps**, with Monte Carlo what-ifs for uncertainty. Milestone-risk forecasts come from **Azure Machine Learning** models.
- LLM agents frame the problem, call these tools, explain trade-offs to planners and negotiate with subcontractors. Because the numbers come from deterministic tools, results are reproducible and explainable.

### 4.6 One AI gateway for models, tools and agents

- **API Management** is the single gateway for LLM traffic (token limits and logging), for the yard integration tools exposed over MCP, and for A2A agent APIs. For A2A, it mediates JSON-RPC operations to the agent backend, applies policies, exposes the agent card and, with Application Insights, adds OpenTelemetry GenAI attributes such as the agent ID.
- Foundry Control Plane needs an AI gateway for its advanced governance features; in this design, API Management plays that role.
- **Front Door with WAF** is the only public entry point. Everything else is reached through private endpoints.

### 4.7 A fair and isolated subcontractor ecosystem

- Subcontractors keep their own agent platforms. A2A is an open protocol, Microsoft Agent Framework can wrap any A2A-compliant endpoint as an agent, and API Management governs the traffic in both directions.
- Each subcontractor has its own partner identity (Entra External ID / B2B, OAuth client credentials plus mTLS), its own gateway product and quota, and separate negotiation threads.
- Fair dealing: the same rules and data views for every subcontractor, every offer and counter-offer kept in WORM storage, and periodic evaluation of outcomes for fairness.

### 4.8 Evidence and auditability built in

- **Ledger tables in Azure SQL Database** keep a tamper-evident schedule history (proposal → approver → commit). Database digests and verification provide evidence if data is tampered with.
- **Immutable Blob Storage (WORM)** keeps class-society evidence and negotiation records. While a retention policy or legal hold applies, the data can't be modified or deleted.
- **OpenTelemetry traces** in Azure Monitor and Application Insights cover every agent step, tool call and A2A message. They are linked to ledger entries by run ID, so each decision can be replayed.

### 4.9 Identity and zero-trust networking

- **Microsoft Entra Agent ID** gives every agent its own identity with owners and sponsors, so each agent has a named accountable person — for example, the Head of Yard Safety for the Skill & Safety Sequencing Agent. Conditional Access applies to agents, and PIM controls privileged access for people.
- Hub-spoke VNets, private endpoints, egress control with Azure Firewall and Agent Service private networking (bring-your-own VNet) keep traffic off the public internet. Yards connect over ExpressRoute.

### 4.10 The control tower lives where planners already work

- Planners review ranked options and approve, reject or ask for alternatives in **Teams / Microsoft 365 Copilot** through adaptive cards. Agents built in Foundry can be published to Teams and Microsoft 365 Copilot.
- **Power BI** dashboards on **Microsoft Fabric** show dock adherence, subcontractor cost variance and delivery risk per hull from the same live data that drives the agents.

## 5. Advantages

### 5.1 Contribution to business outcomes

| Target | How the architecture contributes |
|---|---|
| Dock schedule adherence +10 points | The schedule is updated continuously from live MES and IoT events. Conflicts are detected as they appear, and solver-backed ranked options let planners decide during the shift instead of reworking the schedule overnight. |
| Subcontractor idle / overtime cost −15% | As soon as the plan changes, work-package windows are renegotiated with 200 subcontractors in parallel over A2A, so crews are not left waiting or pushed into overtime. |
| Design-change replanning from days to hours | L4 impact analysis inside the client enclave feeds the re-plan automatically. People review ranked options instead of rebuilding the schedule by hand. |
| On-time delivery across the backlog | Milestone-risk forecasts per hull and weather-aware recovery proposals surface slippage early, while there is still dock time to recover. |

### 5.2 Architectural advantages

- **Safety and accountability by construction** — the commit gate, read-only PTW access and human-issued permits are enforced through identities and APIs, not through instructions in a prompt. Every agent has a named accountable person.
- **Sovereignty without fragmentation** — one control tower serves every yard, client and subcontractor while each data class stays in its enclave or country. Boundaries are crossed only through small, explicit contracts: impact deltas, pseudonymised IDs and work-package fields.
- **Open ecosystem** — with the open A2A protocol, 200 subcontractors keep their own agent stacks; none of them has to be onboarded to the yard's platform.
- **Explainable, reproducible decisions** — deterministic solvers and ML models produce the numbers, and LLM agents explain them. The ledger, WORM storage and traces make every decision auditable for owners and class societies.
- **Managed services, low operational load** — Foundry Agent Service, API Management, Event Hubs, Fabric and Durable Task Scheduler are managed services, and hosted agents scale to zero with stateful resume.
- **Autonomy raised step by step** — every agent can start at "recommend only"; autonomy is raised one agent at a time as continuous evaluation, red-teaming results and the audit trail build confidence.
- **Model choice per data class** — global deployments where the data allows it, and regional or enclave deployments where workforce or client data requires it.

## 6. Assumptions and open points

- **Regions and models** — for each yard country, confirm that the required models are available with a regional deployment type. Where there is no Azure region, validate which services and models can run on Azure Local with Azure Arc.
- **Preview features** — some capabilities used here, such as parts of Foundry Control Plane and Foundry IQ, are in preview. Confirm general availability before production use.
- **Orchestrator hosting** — the Durable Task extension supports hosting on Azure Functions and on your own compute. Validate running it inside a Foundry hosted agent in a proof of concept, or host the durable orchestrator on Azure Functions Flex Consumption or Container Apps.
- **A2A binding** — API Management supports only JSON-RPC-based A2A agent APIs, so agree on the JSON-RPC binding with subcontractors.
- **Licensing** — extending Microsoft Entra security features such as Conditional Access to agents requires Microsoft Agent 365.
- **System integration** — MES, 4D planning and PTW vendors need to provide APIs or adapters for the MCP tools. PTW integration is read-only by design.
- **Scope** — this is a reference architecture. Sizing, SKUs, disaster recovery and cost require a separate detailed design.

## 7. How to read the diagram

| Element | Meaning |
|---|---|
| Lavender tile with an L2 / L3 / L4 badge | Agent and its autonomy level (amber L2, blue L3, green L4) |
| Orange tiles at the top | People: the safety team and yard planners |
| Dark numbered circles | End-to-end flows ①–⑦ in section 3 |
| Grey solid line | Data, events and tool calls |
| Purple solid line | Agent-to-agent (workflow, A2A) |
| Blue solid line | Model, knowledge and tool calls (LLM, MCP) |
| Orange dashed line | Human approval or human action |
| Green dashed line | Minimised data (pseudonymised, delta only) |

Zone colours: grey dashed for on-premises and external parties, orange dashed for the in-country region, blue for the shared landing zone, stacked purple for the per-client enclaves, teal for Microsoft 365 and Fabric, and a grey band for cross-cutting governance.

Icons come from the Azure icon library built into draw.io. On-premises systems and services that have no icon in that library (for example, Microsoft Purview, Microsoft Fabric and Microsoft Teams) are shown as labelled tiles with a coloured bar.

## 8. References

- [What is Microsoft Foundry Agent Service?](https://learn.microsoft.com/en-us/azure/foundry/agents/overview)
- [Hosted agents in Foundry Agent Service](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agents)
- [What is Microsoft Foundry Control Plane?](https://learn.microsoft.com/en-us/azure/foundry/control-plane/overview)
- [What is Foundry IQ?](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/what-is-foundry-iq)
- [Deployment types for Microsoft Foundry Models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/deployment-types)
- [Durable Task extension for Microsoft Agent Framework](https://learn.microsoft.com/en-us/azure/durable-task/sdks/durable-agents-microsoft-agent-framework)
- [A2A agent service — Microsoft Agent Framework](https://learn.microsoft.com/en-us/agent-framework/integrations/by-component/agent-services/a2a)
- [Import an A2A agent API — Azure API Management](https://learn.microsoft.com/en-us/azure/api-management/agent-to-agent-api)
- [validate-content policy — Azure API Management](https://learn.microsoft.com/en-us/azure/api-management/validate-content-policy)
- [What is Microsoft Entra Agent ID?](https://learn.microsoft.com/en-us/entra/agent-id/what-is-microsoft-entra-agent-id)
- [Agent identities in Microsoft Entra Agent ID](https://learn.microsoft.com/en-us/entra/agent-id/agent-identities)
- [Ledger documentation — Azure SQL](https://learn.microsoft.com/en-us/azure/azure-sql/database/ledger-landing?view=azuresql)
- [Immutable storage for blob data — Azure Storage](https://learn.microsoft.com/en-us/azure/storage/blobs/immutable-storage-overview)
- [Get Tropical Storm Forecast — Azure Maps Weather](https://learn.microsoft.com/en-us/rest/api/maps/weather/get-tropical-storm-forecast?view=rest-maps-2026-01-01)
- [What is Azure IoT Operations?](https://learn.microsoft.com/en-us/azure/iot-operations/overview-iot-operations)
- [Azure architecture icons](https://learn.microsoft.com/en-us/azure/architecture/icons/)

_Last updated: 2026-12-11_
