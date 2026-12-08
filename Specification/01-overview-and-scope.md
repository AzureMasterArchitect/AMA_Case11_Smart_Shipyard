# 01 — Overview and scope

| Item | Value |
|---|---|
| Source of truth | `Architecture/Case11_Demo_Scenario_Azure_Architecture.drawio` (diagram "Demo scenario (EN)") |
| Reference architecture | `README.md` (full production design; this solution implements the *demo* subset) |
| Business case | `Case11_Smart_Shipyard.md` |
| Status | Approved for implementation |

## 1. Purpose

Build a **deployable, minimum-footprint Azure implementation** of the Case 11 live demo: *"From change order to commit"*. A presenter injects a design change order, a team of agents re-plans the affected hull within about two minutes, and a human planner commits one of three ranked recovery options with their own token. The commit is recorded in a tamper-evident ledger.

The solution must be:

- deployable end-to-end with `azd up` (Bicep infrastructure plus Python applications);
- seeded with **synthetic** mock data (no real customer, vessel or workforce data);
- runnable **locally without Azure** (offline mode) for development, CI and rehearsal fallback;
- traceable from requirement to code to test (see [12-validation.md](12-validation.md)).

## 2. Demo storyline (two-minute timeline)

| # | Time | Stage | What the audience sees | Components |
|---|---|---|---|---|
| 1 | 0:00–0:20 | **Change lands** | Presenter injects change order `CO-117` from the presenter panel. Hull `H-2601` turns **red** with *N days at risk × USD 0.7–1.4M/day*. | UI, Orchestrator, Design-Change Impact Agent (enclave), Delivery Risk Agent |
| 2 | 0:20–1:10 | **Agents replan** | L4 impact delta arrives from the enclave. A2A re-negotiation with three partners runs in parallel with the safety gate. The off-contract offer from SUB-C is **rejected** (and its injected instruction is flagged). Hot work without a valid permit is **held**. | Orchestrator, Subcontractor Negotiation Agent, APIM A2A gateway, mock partners, Skill & Safety Sequencing Agent, Yard tools MCP |
| 3 | 1:10–1:45 | **Ranked recovery** | The solver re-sequences the hull. Three options appear, ranked by *days recovered*, *added cost* and *dock adherence*, each with evidence (offers, permits, contract clauses, solver KPIs). | Yard Schedule Agent, Constraint solver, Delivery Risk Agent, AI Search (Foundry IQ) |
| 4 | 1:45–2:00 | **Planner commits** | The planner approves an option with **their own token**. The Commit API updates the schedule, writes the ledger entry, and the hull turns green or amber. | UI, Schedule Commit API, Azure SQL ledger, Cosmos DB |

Supporting interactions that are not on the timeline:

- **Reset** (presenter panel) re-seeds the operational data in Cosmos DB. Ledger rows are never deleted; they are keyed by run ID.
- **Permit issuance** (safety officer) — a named safety officer issues a hot-work permit in the PTW simulator. Agents can only read permits.
- **Rehearsal** — the run is executed 20 times and success rate, p95 duration and cost per replan are measured.

## 3. In scope

Everything drawn inside the demo diagram:

| Zone | Components |
|---|---|
| Client enclave (own resource group + Foundry resource) | Blob Storage with change orders and synthetic design extracts (PLM stand-in); Design-Change Impact Agent (L4, read-only); enclave Foundry model deployment |
| Control tower resource group | Control-tower demo UI (Container Apps, Entra sign-in); Foundry Agent Service project with the Orchestrator and four agents (Delivery Risk L2, Skill & Safety Sequencing L3, Yard Schedule L2, Subcontractor Negotiation L3); regional Foundry model deployments (reasoning + small); Foundry IQ knowledge (AI Search) with contract clauses and hot-work rules; constraint solver (Container Apps, OR-Tools CP-SAT, min 1 replica); API Management A2A gateway (Basic v2); Schedule Commit API (Functions); Azure SQL ledger (append-only); Cosmos DB (hulls, blocks, docks, work packages, contracts, permits); Yard tools MCP server (Functions, simulated MES / 4D planning / PTW) |
| Subcontractor sandbox (own Container Apps environment) | Three mock A2A partners with scripted replies: A Welding (accepts), B Painting (counter-offer within contract), C Outfitting (premium above cap, rejected) |
| Shared services | Entra ID app registrations, app roles and per-agent identities; Application Insights + Log Analytics; Foundry guardrails and evaluations; Key Vault; Azure Container Registry; private access to the data services: a tower virtual network with private endpoints for the function apps and network security perimeters for the Container Apps (SEC-10) |
| People | Yard planner (presenter) and named safety officer, represented by Entra users holding the `Planner` / `SafetyOfficer` app roles |

## 4. Out of scope

Explicitly left out by the demo diagram. Do **not** implement these; mention them only in documentation as production extensions:

Event Hubs, Azure IoT Operations, Microsoft Fabric, Power BI, Azure Machine Learning, Azure Maps, Front Door/WAF, Entra External ID, Microsoft Purview, Defender for Cloud, Azure Policy, hub-spoke networking with Azure Firewall, private endpoints for the AI services, AI Search, Container Registry and API Management, ExpressRoute, in-country region split, Managed HSM, Durable Task Scheduler, Teams adaptive cards, WORM/immutable Blob Storage, Monte Carlo what-ifs.

## 5. Key assumptions

| ID | Assumption |
|---|---|
| ASM-01 | One Azure subscription and one region (default `japaneast`, overridable with `AZURE_LOCATION`). Every service in the solution must be available in the chosen region. |
| ASM-02 | All data is synthetic. Worker identities are pseudonymised (`W-0xx`). |
| ASM-03 | The deployer has *Owner* (or *Contributor* + *User Access Administrator*) on the subscription, and an Entra role that can create app registrations and assign app roles (e.g., *Cloud Application Administrator*). A no-Graph fallback is specified in [08-infrastructure.md](08-infrastructure.md). |
| ASM-04 | The data services (Cosmos DB, Azure SQL, Key Vault, Storage) have no open public endpoint: the function apps reach them through private endpoints in the tower virtual network, and the Container Apps through network security perimeters that admit only managed identities of the subscription (SEC-10). Tenants often enforce private access with Azure Policy and forbid public IP addresses, so the template creates none. The other endpoints are public for the demo, and every one of them authenticates callers (Entra tokens, Easy Auth or APIM subscription keys) or is reachable only inside its Container Apps environment. |
| ASM-05 | A two-minute demo requires deterministic, repeatable results. Numbers (days, costs, adherence) always come from deterministic code. LLMs reason over those numbers, explain them and screen text; they never invent them. |

## 6. Glossary

| Term | Meaning |
|---|---|
| CO | Change order from the ship owner/design office (e.g., `CO-117`) |
| Impact delta | The only data that leaves the enclave: affected activity IDs, duration deltas and dock needs |
| WP | Work package subcontracted to a partner (e.g., `WP-H2601-WELD-ER`) |
| Contract envelope | Contract limits for a WP (max price delta, max window shift, notice); implemented as code in `check_offer` |
| PTW | Permit-to-Work system (simulated); hot work needs a valid permit |
| Hot work | Welding, cutting or grinding that needs a hot-work permit and certified welders |
| Run | One end-to-end replan for one change order, identified by `runId` |
| Proposal | The three ranked options produced by a run; stored in Cosmos DB `proposals` |
| Ledger | Append-only SQL ledger table recording PROPOSAL → APPROVAL/REJECTION → COMMIT rows |
| L2 / L3 / L4 | Autonomy levels: recommend / act within guardrails / autonomous analysis (read-only) |
| Offline mode | `LLM_MODE=offline` + `DATA_BACKEND=local`: the full scenario runs without Azure, using deterministic narration templates and local JSON/SQLite stores |
