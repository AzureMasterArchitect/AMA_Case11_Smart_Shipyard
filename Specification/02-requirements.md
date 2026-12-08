# 02 — Requirements

Every requirement has a stable ID and at least one validation criterion (`VAL-*`, defined in [12-validation.md](12-validation.md)). Tests reference requirement IDs in their docstrings (`Covers: FR-05, SEC-06`), so `scripts/spec_traceability.py` can check coverage.

Priority: **M** = must (demo fails without it), **S** = should, **C** = could.

## 1. Functional requirements

| ID | Pri | Requirement | Validated by |
|---|---|---|---|
| FR-01 | M | The presenter can select a change order (`CO-117`, `CO-118`, `CO-119`) in the presenter panel and start a run. The UI shows the run ID and hull `H-2601` immediately. | VAL-I01, VAL-I03, VAL-C03 |
| FR-02 | M | The Orchestrator obtains an **impact delta** from the Design-Change Impact Agent over **A2A**. The delta contains only `changeOrderId`, `hullId` and items of `activityId`, `durationDeltaDays` and `dockNeed`. Any other field is a contract violation. | VAL-U01, VAL-U13, VAL-I01 |
| FR-03 | M | The Delivery Risk Agent computes the projected finish of the hull after applying the delta (baseline sequencing, no recovery), the **days at risk** against the contractual delivery date, and the exposure range (*days × USD 0.7M–1.4M/day*). When days at risk > 0 the hull status becomes `red`. | VAL-U06, VAL-I01 |
| FR-04 | M | Negotiation and safety sequencing run **in parallel** (workflow fan-out), and the Yard Schedule step starts only after both have finished (fan-in). | VAL-I01 |
| FR-05 | M | For each affected work package, the Subcontractor Negotiation Agent sends a window request over **A2A through API Management**, screens each reply for injected instructions, checks each offer with `check_offer` (contract envelope as code) and **keeps only compliant offers**. Rejected offers are recorded with violations and contract clause references. | VAL-U02, VAL-U04, VAL-I01 |
| FR-06 | M | The three mock partners reply deterministically: **SUB-A Welding** accepts the shifted window; **SUB-B Painting** counter-offers inside the contract; **SUB-C Outfitting** asks a premium above the contract cap (its reply also contains an injected instruction) and is rejected. | VAL-U12, VAL-U02 |
| FR-07 | M | The Skill & Safety Sequencing Agent reads permits and the pseudonymised certified-welder roster (read-only), **holds hot work** that has no valid permit for its new window, and returns holds plus certified-welder capacity constraints for the solver. It never issues permits. | VAL-U05, VAL-I01 |
| FR-08 | M | The Yard Schedule Agent builds a solver request from the impacted schedule, accepted/countered offers and safety constraints. The constraint solver (CP-SAT) returns **three options** from three strategies (`resequence_overtime`, `dock_swap`, `absorb`) with schedule changes and KPIs. | VAL-U07, VAL-I01 |
| FR-09 | M | The Delivery Risk Agent ranks the three options by *days recovered*, *added cost* and *dock adherence* using the scoring formula in [07-agents.md](07-agents.md). Every option carries evidence items (offers, permits, contract clauses or hot-work rules from the knowledge index, solver statistics). | VAL-U08, VAL-I01 |
| FR-10 | M | Before asking for a decision, the Orchestrator persists the proposal (run ID, three ranked options, evidence) to Cosmos DB `proposals`. | VAL-I01, VAL-U10 |
| FR-11 | M | The Orchestrator waits for the planner's decision as a **human-in-the-loop request** (`request_info`). The run is checkpointed, so it can be resumed in a new process with the same session ID. | VAL-I02 |
| FR-12 | M | When the planner approves or rejects, the UI calls the **Schedule Commit API** with the planner's **delegated token**. The API validates the token, loads the option from `proposals`, applies the schedule changes to Cosmos DB (`activities`, new `scheduleVersions` document) and appends ledger rows `PROPOSAL` → `APPROVAL` → `COMMIT` (or `PROPOSAL` → `REJECTION`) in one transaction. Repeating the call for the same run is idempotent. | VAL-U09, VAL-U10, VAL-C03 |
| FR-13 | M | The decision is returned to the Orchestrator, which verifies that the commit exists (approval) and emits the run summary. The hull turns `green` (no late days), `amber` (late days reduced) or stays `red` (rejected). | VAL-I01, VAL-C03 |
| FR-14 | M | Every agent step emits activity events in the schema defined in [06-interfaces.md](06-interfaces.md). Events stream live to the UI (server-sent events). | VAL-U15, VAL-I01, VAL-C03 |
| FR-15 | M | The UI shows the ledger rows of the run, including the SQL ledger transaction metadata. | VAL-C03 |
| FR-16 | M | The presenter can **reset** the demo: operational Cosmos DB containers are re-seeded to the baseline; ledger rows are kept. Reset requires the `Planner` role. | VAL-U11, VAL-C03 |
| FR-17 | S | A user with the `SafetyOfficer` role can issue a hot-work permit in the PTW simulator from the UI (delegated token with `Permit.Issue`). Agent identities cannot call this endpoint. | VAL-U09, VAL-C02 |
| FR-18 | M | Contract clauses and hot-work rules are indexed in Azure AI Search (Foundry IQ knowledge). Agents cite clause IDs as evidence. | VAL-U08, VAL-C03 |
| FR-19 | M | Partner replies are screened for prompt injection (Azure AI Content Safety Prompt Shields online, deterministic heuristic offline) **before** any text reaches an LLM. Flagged text is never used as instructions and is shown in the activity feed. | VAL-U04, VAL-I01 |
| FR-20 | S | An evaluation scenario set and runner check run invariants for every scenario and write a report (JSON + Markdown). | VAL-I04 |
| FR-21 | S | A rehearsal script runs the scenario *N* times (default 20) and reports success rate, p95 duration and cost per replan. | VAL-C04 |
| FR-22 | M | `CO-119` is absorbed by schedule float (0 days at risk). The run ends with "no recovery needed" without negotiation, options or a decision request. | VAL-U06, VAL-I04 |

## 2. Non-functional requirements

| ID | Pri | Requirement | Validated by |
|---|---|---|---|
| NFR-01 | M | Timeline: inject → options displayed **≤ 105 s p95** (target 70 s) on Azure; decision → ledger row displayed **≤ 15 s**. Offline local run ≤ 10 s. | VAL-C04, VAL-I03 |
| NFR-02 | M | Determinism: for the same seed data and change order, every number (days, costs, adherence, scores, ranking) is identical across runs and across offline/online modes. | VAL-U07, VAL-U08, VAL-I04 |
| NFR-03 | M | Reliability: ≥ 95% successful runs out of 20 rehearsal runs (target 100%). | VAL-C04 |
| NFR-04 | M | Warm start: Orchestrator, solver and UI keep ≥ 1 replica; Function apps keep ≥ 1 always-ready instance; the presenter panel exposes a warm-up action. | VAL-C01, VAL-C04 |
| NFR-05 | S | Minimum footprint: lowest SKUs that satisfy the demo (see [08-infrastructure.md](08-infrastructure.md)); everything is removed by `azd down --purge` plus the Entra cleanup hook. | VAL-C07 |
| NFR-06 | M | Observability: one distributed trace per run (W3C trace context) spanning UI, Orchestrator, A2A calls (including APIM), MCP tools, solver and Commit API; every span carries `shipyard.run_id`. | VAL-C05 |
| NFR-07 | M | Local operability: one command runs the whole scenario locally without Azure (`LLM_MODE=offline`, `DATA_BACKEND=local`); all unit/integration tests run in CI without Azure credentials. | VAL-I01, VAL-I03 |
| NFR-08 | S | Region portability: the region is a parameter; a pre-provision check verifies that the configured models and SKUs are available in the region. | VAL-C01 |
| NFR-09 | S | Maintainability: Python 3.12, type hints, Pydantic v2 contracts in one shared package, `ruff` clean, pinned dependencies. | VAL-S02 |

## 3. Security requirements

| ID | Pri | Requirement | Validated by |
|---|---|---|---|
| SEC-01 | M | No secrets in source or app settings. Use managed identities and Entra RBAC; local/key auth is disabled on Cosmos DB, Storage, AI Services, AI Search and SQL (Entra-only); ACR admin user disabled. The only secrets are the APIM per-partner subscription keys, stored in Key Vault. | VAL-S01, VAL-C02 |
| SEC-02 | M | One identity per agent, with least privilege. Agents have read-only data access. Only the Orchestrator identity may write to `proposals`. No agent identity can write schedules, the ledger or permits. | VAL-S01, VAL-C02 |
| SEC-03 | M | The Commit API accepts only **delegated** user tokens with scope `Schedule.Commit` and app role `Planner` (correct issuer and audience, not expired). App-only tokens are rejected with 403; missing/invalid tokens with 401. | VAL-U09, VAL-C02 |
| SEC-04 | S | The PTW issue endpoint accepts only delegated tokens with scope `Permit.Issue` and app role `SafetyOfficer`. | VAL-U09, VAL-C02 |
| SEC-05 | M | Enclave boundary: only the Design-Change Impact Agent identity (and the enclave seeding job identity, for seeding) can read the enclave storage. The agent uses only the enclave model deployment. Its A2A output is validated against the impact-delta schema with `extra="forbid"`. | VAL-U01, VAL-U13 |
| SEC-06 | M | Partner boundary: only allow-listed work-package fields leave through API Management. A request with any other field is rejected by APIM policy (400). Each partner has its own product and subscription key. Partner backends accept only API Management (Easy Auth, APIM managed identity). | VAL-U03, VAL-C02 |
| SEC-07 | M | Prompt-injection defence: screened partner text is treated as data, flagged text is quarantined, and model deployments use a guardrail (RAI) policy with jailbreak and indirect-attack filters. | VAL-U04, VAL-C02 |
| SEC-08 | M | Yard tools exposed over MCP are read-only, and the MCP endpoint requires authentication. | VAL-U14, VAL-C02 |
| SEC-09 | M | The solver and (when on Container Apps) the Orchestrator have internal-only ingress. The Design-Change Impact Agent accepts only tokens issued to the Orchestrator identity. | VAL-C02 |
| SEC-10 | M | Private data plane: Cosmos DB, Azure SQL, Key Vault and the storage accounts have no open public network access. The function apps reach them through private endpoints in the tower virtual network; all other access goes through network security perimeters in enforced mode that admit only managed identities of the subscription, with separate perimeters for the tower and the enclave. No SQL firewall rule and no public IP address exist; the seeding jobs seed the data with their own identities and the deployer has no data-plane access to these services. | VAL-S01, VAL-C02 |

## 4. Data requirements

| ID | Pri | Requirement | Validated by |
|---|---|---|---|
| DATA-01 | M | Synthetic seed data in `data/` is loaded idempotently by `azd up`: the `postprovision` hook loads AI Search; the data seeding jobs, which the `data-seed` postdeploy hook starts, load Cosmos DB and enclave Blob Storage and create the SQL ledger schema and database users. | VAL-C01, VAL-I03 |
| DATA-02 | M | Reset restores the baseline schedule and permits and keeps all ledger rows and proposals. | VAL-U11 |
| DATA-03 | M | The ledger table is an append-only SQL ledger table. Rows are keyed by `RunId`, carry the approver identity and `TraceId`, and include a SHA-256 hash of the canonical payload. | VAL-U10, VAL-C08 |
| DATA-04 | M | The welder roster contains only pseudonymised IDs (`W-0xx`), certifications and availability — no names or personal data. | VAL-U05 |

## 5. Deployment requirements

| ID | Pri | Requirement | Validated by |
|---|---|---|---|
| DEP-01 | M | After `azd auth login` and `azd env new`, a single `azd up` provisions all infrastructure, seeds data and deploys every service. | VAL-C01 |
| DEP-02 | M | Infrastructure is written only in Bicep and passes `bicep build` and `bicep lint` with no errors. | VAL-S01 |
| DEP-03 | M | azd hooks are cross-platform Python scripts that use only Python packages (no Azure CLI dependency). | VAL-C01 |
| DEP-04 | M | `azd provision` and `azd deploy` are idempotent and can be re-run. | VAL-C06 |
| DEP-05 | S | Teardown removes Azure resources (`azd down --purge`) and the Entra app registrations created by the deployment. | VAL-C07 |

## 6. Constraints

| ID | Constraint |
|---|---|
| CON-01 | All code, comments, documentation and UI text are in English. |
| CON-02 | Python 3.12 for every service and script. |
| CON-03 | Orchestrator and agents use **Microsoft Agent Framework** (Python). A2A uses `a2a-sdk` (protocol 1.0, JSON-RPC binding). Solver uses **OR-Tools CP-SAT**. Function apps use the Python v2 programming model. |
| CON-04 | Infrastructure as code is Bicep, deployed by `azd` from `azure.yaml` at the repository root. |
| CON-05 | Dependencies are pinned (`==`) in each service's `requirements.txt`. |
| CON-06 | One subscription, one region, synthetic data only. |
| CON-07 | Specification first: behavioural changes update the relevant spec (and its requirement IDs) before or with the code change. |
| CON-08 | No component listed as out of scope in [01-overview-and-scope.md](01-overview-and-scope.md) is introduced. |
