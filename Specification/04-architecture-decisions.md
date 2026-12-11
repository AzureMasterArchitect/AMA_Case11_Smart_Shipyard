# 04 — Architecture decision records

Format: context → decision → consequences. Status values: *Accepted*, *Superseded by ADR-xx*.

<a id="adr-01"></a>
## ADR-01 — Deterministic core, LLM narration

**Status:** Accepted

**Context.** The demo is presented live and rehearsed 20 times (NFR-03). Numbers on screen (days at risk, cost, adherence, ranking) must be identical on every run (NFR-02) and must be defensible.

**Decision.** All numbers come from deterministic Python code in `src/shared/shipyard_common`: impact derivation, projection, offer checks, safety assessment, CP-SAT solving, ranking and evidence. LLMs are used only to (a) write the one-paragraph narrative of each option and the run summary from those numbers (tower small model; the reasoning model writes the decision briefing), and (b) write the human-readable change summary that stays inside the enclave (enclave small model, 05 §5). Prompt-injection screening uses Prompt Shields and a deterministic heuristic, not an LLM (ADR-13). A narrative is rejected and replaced by the template narrative if it contains a number that is not in the facts given to the model (07 §8).

**Consequences.** Offline mode (`LLM_MODE=offline`) produces the same numbers as online mode. Tests can assert golden values. LLM latency is off the critical path except for narration, which has a timeout and a template fallback.

<a id="adr-02"></a>
## ADR-02 — Orchestrator hosting: Container Apps by default, Foundry hosted agent optional

**Status:** Accepted

**Context.** The diagram places the Orchestrator in the Foundry Agent Service as a *hosted agent* with the state kept in the hosted-agent store. Hosted agents are generally available, and so is their azd integration. They fit agents that run in per-session sandboxes and scale to zero after a configurable idle timeout. The demo Orchestrator is a different workload: one always-on service with its own run API and server-sent events (06 §2, FR-14), whose single replica holds the event streams of active runs and must stay warm (NFR-01, NFR-04). It also integrates with the tower Container Apps environment: the UI calls it and it calls the solver, both over internal ingress (SEC-09) without a virtual network (ADR-16); its container app carries one user-assigned managed identity per agent (ADR-03). Container Apps gives explicit control over replicas, ingress and identities, and the Orchestrator deploys like the other container services, so one `azd up` deploys every service (DEP-01).

**Decision.** The Orchestrator image serves the Foundry hosted-agent compatible port (8088) and is deployed to **Azure Container Apps** (internal ingress, min 1 / max 1 replica) by default. Checkpoints are stored in Cosmos DB (`checkpoints`) through the Agent Framework `CosmosCheckpointStorage`. The same image may optionally be registered as a Foundry hosted agent (`src/orchestrator/agent.yaml`, `azd` service `orchestrator-hosted`, documented in [11-deployment.md §9](11-deployment.md#9-optional-foundry-hosted-agent)). This path is not part of the acceptance criteria.

**Consequences.** One replica keeps in-memory event streams consistent; a restart is survivable because runs and checkpoints are persisted (FR-11). The Foundry project still exists, holds the model deployments and the AI Search connection, and is ready for the hosted-agent path. That path fits when per-session sandboxes and scale to zero matter more than a warm, always-on service.

<a id="adr-03"></a>
## ADR-03 — Four agents as workflow executors with one managed identity each

**Status:** Accepted

**Context.** The diagram shows four control-tower agents and demands "one identity per agent, read-only scopes". Separate deployments per agent would add four more cold-start risks and network hops.

**Decision.** The Delivery Risk, Skill & Safety Sequencing, Yard Schedule and Subcontractor Negotiation agents are Agent Framework executors inside the Orchestrator process. Each agent has its **own user-assigned managed identity**, all attached to the Orchestrator container app. Each agent obtains tokens only with its own client ID (`<AGENT>_CLIENT_ID`), so every downstream call (MCP, AI Search, models, Key Vault) is attributable to that agent and authorised by that identity's role assignments.

**Consequences.** Least privilege is enforced per agent through RBAC, even inside one process. Logs and traces carry the agent identity. The process boundary is shared, which is acceptable for a demo; production would split agents into separate deployments.

<a id="adr-04"></a>
## ADR-04 — A2A protocol 1.0 with structured data parts

**Status:** Accepted

**Context.** Agent-to-agent calls cross trust boundaries (enclave, partners) and must be machine-checkable.

**Decision.** Use `a2a-sdk` 1.3 (protocol 1.0, JSON-RPC binding, method `SendMessage`). Requests and replies carry exactly **one data part** (`{"data": {...}, "mediaType": "application/json"}`) whose content is a Pydantic contract (`ImpactRequest`/`ImpactDelta`, `WorkPackageRequest`/`PartnerOffer`). Servers reply with a single agent message (no long-running tasks, no streaming). Agent cards declare `streaming: false`.

**Consequences.** APIM can enforce an allowlist on JSON paths. Free text from partners appears only in `PartnerOffer.note`, which is screened and quarantined.

<a id="adr-05"></a>
## ADR-05 — API Management Basic v2 as the A2A gateway with plain HTTP APIs

**Status:** Accepted

**Context.** The diagram requires "one A2A API per partner · only work-package fields leave · per-partner keys · A2A traces". The APIM *A2A agent API* type can be imported only in the portal. It has no ARM/Bicep representation (API version `2024-05-01` and `2025-09-01-preview` support `http|soap|websocket|graphql|odata|grpc|mcp` only).

**Decision.** Create one **HTTP API per partner** (`partner-welding`, `partner-painting`, `partner-outfitting`) with operations `POST /` (JSON-RPC) and `GET /.well-known/agent-card.json`. Each API is in its own product with its own subscription key (stored in Key Vault). The inbound policy enforces the allowlist from `src/shared/shipyard_common/data/wp_allowlist.json` (loaded by Bicep), a body-size limit, and a rate limit. It then authenticates to the backend with the user-assigned managed identity `id-apim` (a user-assigned identity is used because its client ID is known at deployment time and is needed for the partner app's `allowedApplications`). The outbound policy rewrites the agent card URL to the gateway URL and limits the response size. Application Insights diagnostics log every A2A call.

**Consequences.** The behaviour matches the A2A API type closely, and everything is deployable with Bicep. If the A2A API type becomes available in ARM, migrate without changing clients.

<a id="adr-06"></a>
## ADR-06 — OR-Tools CP-SAT solver as a separate stateless service

**Status:** Accepted

**Decision.** The solver is a FastAPI service (`POST /solve`) that wraps `shipyard_common.solver_core`. It runs with `num_workers=1`, a fixed `random_seed` and `max_deterministic_time` for repeatable results. It has internal ingress only and keeps min 1 replica. One request returns the three strategies (`resequence_overtime`, `dock_swap`, `absorb`).

**Consequences.** Solving is deterministic and independent of wall-clock load. OR-Tools is installed only in the solver image (and in local dev).

<a id="adr-07"></a>
## ADR-07 — Commit through the planner's delegated token (OBO), ledger in Azure SQL

**Status:** Accepted

**Context.** "Agents propose, people commit": the only write path to the schedule is the planner's own token. The diagram labels the approve edge "planner's token (OBO)".

**Decision.** The SPA signs the user in with MSAL.js (authorization code + PKCE) and gets a token for the UI API (`api://<shipyard-ui>/user_impersonation`). For approve, reject, reset and permit issue, the BFF performs the **on-behalf-of** flow (MSAL Python, confidential client whose credential is a federated identity credential backed by `id-ui` — no secret). It calls the Commit API with the resulting delegated token for `shipyard-api`. The Commit API validates the token in code: issuer, audience, expiry, `scp` contains `Schedule.Commit` (or `Permit.Issue`) and `roles` contains `Planner` (or `SafetyOfficer`). App-only tokens are rejected (403). The ledger is an **append-only SQL ledger table**. One transaction inserts `PROPOSAL` → `APPROVAL` → `COMMIT` (or `PROPOSAL` → `REJECTION`). A unique index on (`RunId`, `EntryType`) makes the call idempotent.

**Consequences.** No agent identity holds `Schedule.Commit` (agents are not assignable to delegated scopes). SQL ledger digests can be verified (`sys.sp_verify_database_ledger`).

<a id="adr-08"></a>
## ADR-08 — Yard tools on Azure Functions MCP extension (Flex Consumption)

**Status:** Accepted

**Decision.** The yard tools use the Python v2 programming model with `@app.mcp_tool()` triggers (extension bundle `[4.*, 5.0.0)`). `host.json` sets `extensions.mcp.system.webhookAuthorizationLevel = "Anonymous"`. Authentication is enforced by App Service Authentication (Easy Auth), which accepts only tokens for the `shipyard-tools` application issued to the four tool-reading identities (`id-orchestrator`, `id-agent-risk`, `id-agent-safety`, `id-agent-negotiation`; the Yard Schedule Agent only calls the solver). The application requires app-role assignment (`Tools.Read`), so no other identity in the tenant can obtain a token for it. All tools are read-only. The tool logic lives in plain functions (`src/yard_tools/yard_tools/tools.py`), so it is unit-testable and callable in-process in offline mode.

**Consequences.** One always-ready instance avoids cold starts. Shared code is vendored into the function package by a `prepackage` hook (Functions deployments cannot include files outside the project folder).

<a id="adr-09"></a>
## ADR-09 — Cosmos DB serverless, Entra-only, container-scoped RBAC

**Status:** Accepted

**Decision.** One serverless account with `disableLocalAuth: true` and one database `shipyard`. Containers and partition keys are defined in `store.CONTAINERS` and mirrored in Bicep, which creates every container (data-plane RBAC cannot create containers). The four agent identities get **no** Cosmos DB role: they read yard data only through the read-only MCP yard tools. The Orchestrator identity gets *Data Contributor* scoped to the `proposals`, `runs` and `checkpoints` containers only, and passes an existing container client to `CosmosCheckpointStorage`. The Commit API gets *Data Contributor* on the database (it applies schedules, writes permits and reseeds). Yard tools get *Data Reader* on the database. The tower seeding job identity (`id-seed-tower`) gets *Data Contributor* for seeding; the deployer gets no data-plane role ([ADR-16](#adr-16)).

**Consequences.** Every yard-data read by an agent is a visible, attributable MCP tool call (`tool.call` events). The Orchestrator cannot change schedules or permits even if its code is compromised.

<a id="adr-10"></a>
## ADR-10 — Entra applications created by Bicep (Microsoft Graph extension)

**Status:** Accepted

**Decision.** Use the GA Microsoft Graph Bicep extension (`br:mcr.microsoft.com/bicep/extensions/microsoftgraph/v1.0:1.0.0`) to create five app registrations (`shipyard-api`, `shipyard-ui`, `shipyard-enclave`, `shipyard-tools`, `shipyard-partners`), their service principals, scopes, app roles, the federated credential for OBO, the pre-authorisation of the UI on the API, and the app-role assignments for managed identities and for the deploying user. A `postdown` hook deletes the applications, because `azd down` does not remove Graph resources. If the deployer cannot create applications, `entraMode=existing` takes client IDs from environment variables instead (08 §6).

<a id="adr-11"></a>
## ADR-11 — Local mode switches

**Status:** Accepted

**Decision.** `LLM_MODE`, `DATA_BACKEND` and `AUTH_MODE` select offline/local implementations behind the same interfaces (`store.Store`, `knowledge.Knowledge`, in-process A2A/MCP/solver adapters, SQLite ledger). `AUTH_MODE=dev` is refused unless `DATA_BACKEND=local`.

**Consequences.** CI runs the full scenario without Azure credentials (NFR-07). The Azure-specific adapters are thin and covered by cloud validation (VAL-C*).

<a id="adr-12"></a>
## ADR-12 — Subscription-scope Bicep with three resource groups

**Status:** Accepted

**Decision.** `infra/main.bicep` targets the subscription and creates `rg-<env>-tower`, `rg-<env>-enclave` and `rg-<env>-partners`. azd services set `resourceGroup: ${AZURE_ENCLAVE_RESOURCE_GROUP}` / `${AZURE_PARTNERS_RESOURCE_GROUP}` (the azd schema supports environment-variable substitution) and are otherwise found by the `azd-service-name` tag.

<a id="adr-13"></a>
## ADR-13 — Layered prompt-injection defence

**Status:** Accepted

**Decision.** Partner replies are handled in this order:

1. Contract validation (`PartnerOffer`, `extra="forbid"`).
2. Prompt Shields (`text:shieldPrompt`, documents = `[note]`) online, plus the deterministic heuristic in every mode. Results are merged, and a hit by either flags the reply.
3. `check_offer` in code. The `PROMPT_INJECTION` violation makes an offer non-compliant, citing clause `*-12.1` AI conduct.
4. Flagged text is never placed in a model prompt. The narration sees only the violation codes.
5. Model deployments use a guardrail (RAI) policy with the `Jailbreak` and `Indirect Attack` filters ([08 §3.4](08-infrastructure.md#34-models-foundry)).

<a id="adr-14"></a>
## ADR-14 — Single partner app with three personas

**Status:** Accepted

**Decision.** One Container App in the partner environment serves three A2A agents under `/welding`, `/painting` and `/outfitting`, each with its own agent card and scripted persona (`shipyard_common.partners`). APIM exposes them as three APIs with separate keys.

**Consequences.** One image and one deployment instead of three; the "three external companies" remain separable at the gateway.

<a id="adr-15"></a>
## ADR-15 — UI: FastAPI backend-for-frontend with a static SPA

**Status:** Accepted

**Decision.** The UI container serves a dependency-free static SPA (HTML, CSS, vanilla JavaScript, MSAL.js vendored from npm at image build time) and a FastAPI BFF. The BFF holds the OBO logic, proxies SSE from the internal Orchestrator, and serves runtime configuration (`/api/config`). SSE is consumed with `fetch()` streaming, so the `Authorization` header can be sent.

<a id="adr-16"></a>
## ADR-16 — Private data services: private endpoints for the function apps, network security perimeters for the Container Apps

**Status:** Accepted

**Context.** Tenants commonly enforce private PaaS access with Azure Policy. A *Modify* policy, for example, sets `publicNetworkAccess` to `Disabled` on SQL servers, storage accounts, Key Vaults and Cosmos DB accounts unless the value is `Disabled` or `SecuredByPerimeter`. With public endpoints, such a policy breaks the deployment (SQL firewall rules can no longer be created) and every data-plane call from the apps and from the deployer's machine. The same tenants often make public IP addresses unusable: an *Append* policy adds IP tags to every public IP, which needs the approval-gated subscription feature `Microsoft.Network/AllowBringYourOwnPublicIpAddress`. A Container Apps environment in a virtual network creates such a public IP for outbound traffic, so it can't be created there.

**Decision.**

1. Cosmos DB, the SQL server, Key Vault and the enclave storage set `publicNetworkAccess: SecuredByPerimeter`. Each zone has a network security perimeter (`nsp-tower`, `nsp-enclave`) that associates them in enforced mode and whose only inbound rule admits managed identities of the subscription ([08 §3.10](08-infrastructure.md#310-networking)). The Functions host storage sets `publicNetworkAccess: Disabled`. The SQL server has no firewall rule.
2. The two Flex Consumption apps use virtual network integration with `vnet-tower` and reach the Functions host storage, Cosmos DB and SQL through private endpoints with private DNS zones. Flex Consumption needs no public IP.
3. No Container Apps environment joins a network. The orchestrator, the design agent and the seeding jobs reach the data services through the perimeters with their managed identities, and Azure RBAC decides what each identity may do.
4. Two manually triggered Container Apps jobs with their own identities (`id-seed-tower`, `id-seed-enclave`) seed Cosmos DB, the SQL ledger and the enclave storage ([08 §3.11](08-infrastructure.md#311-data-seeding-jobs)). The `data-seed` postdeploy hook starts them after `azd deploy`. `id-seed-tower` is the SQL server's Microsoft Entra administrator. The deployer keeps no data-plane role on these services.
5. The enclave documents never enter an image or a build context: the hook passes them to one execution of the enclave job.
6. AI Search, Foundry, Container Registry and API Management stay public with Entra or key authentication. The partner environment has no network.

**Alternatives considered.**

- Private endpoints for every caller, with the tower and enclave Container Apps environments in virtual networks: provisioning fails with `SubscriptionNotRegisteredForFeature` where public IPs are tagged, and the feature registration needs approval.
- App Service (Web App for Containers) with virtual network integration for the container workloads: needs App Service plan quota, which subscriptions may not have, and replaces the Container Apps environments, internal ingress and jobs.
- A policy exemption or the policy's opt-out tag with public endpoints: depends on the tenant's policy owner and weakens the data plane.

**Consequences.**

- `azd up` works unchanged in tenants that enforce private data services and tag public IPs, without exemptions, opt-out tags or feature registrations.
- Only managed identities of the subscription pass the perimeters. The deployer's machine and every other caller get HTTP 403 (SQL: login error 42118) even with a valid token.
- Seeding needs no client IP firewall rule and no data-plane role for the deployer. A seeding failure is diagnosed in the job's execution history, and re-running the postdeploy hook repeats it idempotently.
- Network security perimeter support is in public preview for Cosmos DB and Azure SQL Database (generally available for Storage and Key Vault), so its behaviour may still change.
- Additional cost: five private endpoints and five private DNS zones (about USD 40/month in total). The perimeters have no charge.
- Production extensions, such as hub-spoke networking, Azure Firewall egress control and private endpoints for the AI services, AI Search, Container Registry and API Management, remain out of scope (01 §4).
