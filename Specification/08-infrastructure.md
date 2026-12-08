# 08 — Infrastructure (Bicep and azd)

This document defines every Azure resource, identity, role assignment, setting and output that the Bicep templates create, plus the `azure.yaml` services and hooks. It implements [ADR-02, ADR-05, ADR-08, ADR-09, ADR-10, ADR-12 and ADR-16](04-architecture-decisions.md) and the topology in [03 §7](03-architecture.md#7-deployment-topology). Service settings map to the variables in [06 §9](06-interfaces.md#9-configuration).

Tool versions used to verify the templates: Bicep CLI **0.48.1**, azd **1.37.1** (minimum supported **1.25.0**, see §10.1).

## 1. File layout

| Path | Content |
|---|---|
| `azure.yaml` | azd project: services, hooks, `requiredVersions.azd: ">= 1.25.0"` (§10) |
| `infra/main.bicep` | `targetScope = 'subscription'`; parameters (§2); creates the three resource groups; calls the modules; outputs (§9) |
| `infra/main.parameters.json` | Binds parameters to azd environment variables (§2.1) |
| `infra/bicepconfig.json` | Enables the Microsoft Graph extension and the linter rules (§1.1) |
| `infra/modules/identity/identities.bicep` | User-assigned managed identities of the tower RG (§3.1) |
| `infra/modules/identity/entra-apps.bicep` | The five Entra applications, service principals, app-role assignments, federated credential (§5) |
| `infra/modules/tower/monitoring.bicep` | Log Analytics workspace and Application Insights |
| `infra/modules/tower/registry.bicep` | Container registry + `AcrPull`/`AcrPush` assignments |
| `infra/modules/tower/keyvault.bicep` | Key Vault (RBAC mode) |
| `infra/modules/tower/cosmos.bicep` | Cosmos DB account, database, containers, data-plane role assignments, private endpoint |
| `infra/modules/tower/sql.bicep` | Logical server (Entra-only, administrator `id-seed-tower`), ledger database, private endpoint |
| `infra/modules/tower/search.bicep` | AI Search service and role assignments |
| `infra/modules/tower/foundry.bicep` | Tower Foundry resource (AI Services), project, guardrail policy, model deployments, search connection |
| `infra/modules/tower/apim.bicep` | API Management, partner APIs/products/subscriptions, policies, logger, Key Vault secrets |
| `infra/modules/tower/policies/partner-inbound.xml` | Policy template of the `send-message` operation (allowlist, rate limit, backend auth, outbound size check) |
| `infra/modules/tower/policies/partner-agent-card.xml` | Policy template of the `get-agent-card` operation (backend auth, URL rewrite) |
| `infra/modules/tower/function-storage.bicep` | Storage account for the Functions hosts and deployment packages, private endpoints (`blob`, `queue`, `table`) |
| `infra/modules/tower/function-app.bicep` | One Flex Consumption plan + function app (used twice) |
| `infra/modules/shared/container-env.bicep` | Container Apps managed environment (used for all three RGs, none in a virtual network) |
| `infra/modules/shared/container-app.bicep` | Container app with the azd image-upsert pattern (§3.5) |
| `infra/modules/shared/container-job.bicep` | Manually triggered Container Apps job with the azd image-upsert pattern (§3.11) |
| `infra/modules/shared/virtual-network.bicep` | Tower virtual network, subnets, private DNS zones and their links (§3.10) |
| `infra/modules/shared/private-endpoint.bicep` | Private endpoint with its private DNS zone group (§3.10) |
| `infra/modules/shared/network-perimeter.bicep` | Network security perimeter with its profile, inbound access rule and enforced resource associations (§3.10) |
| `infra/modules/shared/role-assignment.bicep` | Generic RG-scoped role assignment helper (cross-RG assignments) |
| `infra/modules/enclave/storage.bicep` | Enclave storage account, blob containers, role assignments |
| `infra/modules/enclave/foundry.bicep` | Enclave Foundry resource, project, guardrail policy, `small` deployment |
| `infra/modules/enclave/enclave.bicep` | Enclave RG composition: storage and its network security perimeter, Foundry, environment, `design-agent` app, enclave seeding job |
| `infra/modules/partners/partners.bicep` | Partner RG composition: environment, `partners` app, Easy Auth `authConfigs` |
| `infra/hooks/preprovision.py`, `postprovision.py`, `postdeploy.py`, `postdown.py`, `requirements.txt` | azd hooks (§10.2) |
| `src/data_seed/Dockerfile`, `requirements.txt` | Image of the data seeding jobs, package `shipyard_seed` (§3.11) |
| `data/sql/001_ledger.sql` | Ledger DDL ([05 §3](05-data-model-and-mock-data.md#3-ledger-azure-sql)) |

Module boundaries may be adjusted during implementation as long as the resources, names, settings and outputs in this document are unchanged.

### 1.1 `bicepconfig.json`

```json
{
  "extensions": {
    "microsoftGraphV1": "br:mcr.microsoft.com/bicep/extensions/microsoftgraph/v1.0:1.0.0"
  },
  "analyzers": {
    "core": {
      "enabled": true,
      "rules": {
        "no-unused-params": { "level": "error" },
        "no-unused-vars": { "level": "error" },
        "outputs-should-not-contain-secrets": { "level": "error" },
        "secure-secrets-in-params": { "level": "error" },
        "use-secure-value-for-secure-inputs": { "level": "error" },
        "no-hardcoded-env-urls": { "level": "error" }
      }
    }
  }
}
```

Modules that create Graph resources start with `extension microsoftGraphV1`. `bicep build infra/main.bicep` and `bicep lint infra/main.bicep` must report **no errors** (DEP-02, VAL-S01). Warnings are reviewed and either fixed or suppressed with a `#disable-next-line <rule>` comment that states the reason.

## 2. Parameters, naming and tags

### 2.1 Parameters (`infra/main.bicep`)

| Parameter | Type / allowed | Default | azd binding (`main.parameters.json`) | Purpose |
|---|---|---|---|---|
| `environmentName` | string (1–20) | — | `${AZURE_ENV_NAME}` | Resource-group names, tags, token |
| `location` | string | — | `${AZURE_LOCATION}` | Region of every resource (default suggestion `japaneast`, ASM-01) |
| `principalId` | string | — | `${AZURE_PRINCIPAL_ID}` | Deployer object ID (data-plane roles, SQL admin, app roles) |
| `principalType` | `User` \| `ServicePrincipal` | `User` | `${AZURE_PRINCIPAL_TYPE=User}` | Role-assignment principal type; app roles for people are skipped for a service principal |
| `llmMode` | `online` \| `offline` | `online` | `${LLM_MODE=online}` | `LLM_MODE` of orchestrator and design agent |
| `entraMode` | `create` \| `existing` | `create` | `${ENTRA_MODE=create}` | §5 / §6 |
| `existingApiClientId`, `existingUiClientId`, `existingEnclaveClientId`, `existingToolsClientId`, `existingPartnersClientId` | string | `''` | `${EXISTING_<X>_CLIENT_ID=}` | Only with `entraMode=existing` (§6) |
| `existingApiAppIdUri`, `existingUiAppIdUri`, `existingEnclaveAppIdUri`, `existingToolsAppIdUri`, `existingPartnersAppIdUri` | string | `''` | `${EXISTING_<X>_APP_ID_URI=}` | Only with `entraMode=existing` (§6) |
| `grantAdminConsent` | bool | `false` | `${GRANT_ADMIN_CONSENT=false}` | Creates tenant-wide delegated grants (§5.4); needs an admin |
| `reasoningModelName` / `reasoningModelVersion` / `reasoningModelCapacity` | string / string / int | `gpt-6.1-sol` / `2026-09-29` / `10` | `${REASONING_MODEL_NAME=gpt-6.1-sol}` … | Tower `reasoning` deployment (§3.4) |
| `smallModelName` / `smallModelVersion` / `smallModelCapacity` | string / string / int | `gpt-6-luna` / `2026-09-22` / `30` | `${SMALL_MODEL_NAME=gpt-6-luna}` … | Tower `small` deployment |
| `enclaveModelCapacity` | int | `10` | `${ENCLAVE_MODEL_CAPACITY=10}` | Enclave `small` deployment (same model as tower `small`) |
| `modelSkuName` | string | `GlobalStandard` | `${MODEL_SKU_NAME=GlobalStandard}` | Deployment SKU of all three deployments |
| `apimPublisherEmail` | string | `noreply@example.com` | `${APIM_PUBLISHER_EMAIL=noreply@example.com}` | Required by APIM |
| `uiExists`, `orchestratorExists`, `solverExists`, `designAgentExists`, `partnersExists`, `dataSeedExists` | bool | `false` | `${SERVICE_UI_RESOURCE_EXISTS=false}`, `${SERVICE_ORCHESTRATOR_RESOURCE_EXISTS=false}`, `${SERVICE_SOLVER_RESOURCE_EXISTS=false}`, `${SERVICE_DESIGN_AGENT_RESOURCE_EXISTS=false}`, `${SERVICE_PARTNERS_RESOURCE_EXISTS=false}`, `${SERVICE_DATA_SEED_RESOURCE_EXISTS=false}` | Image upsert (§3.5, §3.11) |

Capacities are in thousands of tokens per minute. Every default can be changed with `azd env set <VARIABLE> <value>` before `azd provision`.

### 2.2 Naming

`resourceToken = toLower(uniqueString(subscription().id, environmentName, location))` (13 characters). Names are deterministic, so re-running `azd provision` updates the same resources (DEP-04).

| Resource | Name | Resource group |
|---|---|---|
| Resource groups | `rg-<env>-tower`, `rg-<env>-enclave`, `rg-<env>-partners` | — |
| User-assigned identities | `id-<role>-<token>`: `ui`, `orchestrator`, `agent-risk`, `agent-negotiation`, `agent-safety`, `agent-schedule`, `solver`, `yard-tools`, `commit-api`, `apim`, `seed-tower` | tower |
| | `id-design-agent-<token>`, `id-seed-enclave-<token>` | enclave |
| | `id-partners-<token>` | partners |
| Log Analytics / Application Insights | `log-<token>` / `appi-<token>` | tower |
| Container registry | `cr<token>` | tower |
| Key Vault | `kv-<token>` | tower |
| Cosmos DB account | `cosmos-<token>` (database `shipyard`) | tower |
| SQL logical server / database | `sql-<token>` / `shipyard-ledger` | tower |
| AI Search | `srch-<token>` (index `shipyard-knowledge`, created by the hook) | tower |
| Foundry resources (AI Services) | `ais-tower-<token>` (project `shipyard-tower`), `ais-enclave-<token>` (project `shipyard-enclave`) | tower / enclave |
| API Management | `apim-<token>` | tower |
| Functions storage | `st<token>` | tower |
| Flex Consumption plans / function apps | `plan-tools-<token>` / `func-tools-<token>`, `plan-commit-<token>` / `func-commit-<token>` | tower |
| Container Apps environments | `cae-tower-<token>`, `cae-enclave-<token>`, `cae-partners-<token>` | tower / enclave / partners |
| Container apps | `ca-ui-<token>`, `ca-orchestrator-<token>`, `ca-solver-<token>` | tower |
| | `ca-design-agent-<token>` | enclave |
| | `ca-partners-<token>` | partners |
| Enclave storage | `stenc<token>` | enclave |
| Virtual network | `vnet-tower-<token>` (§3.10) | tower |
| Private endpoints | `pe-<resource name>-<sub-resource>`, for example `pe-sql-<token>-sqlserver` | tower |
| Network security perimeters | `nsp-tower-<token>`, `nsp-enclave-<token>` (profile `data`, §3.10) | tower / enclave |
| Container Apps jobs | `caj-seed-tower-<token>` | tower |
| | `caj-seed-enclave-<token>` | enclave |
| Entra applications (`uniqueName`) | `shipyard-api-<token>`, `shipyard-ui-<token>`, `shipyard-enclave-<token>`, `shipyard-tools-<token>`, `shipyard-partners-<token>` | tenant |

Container app and job names are ≤ 32 characters (`ca-design-agent-` + 13 = 29, `caj-seed-enclave-` + 13 = 30).

No resource name contains a word that Azure reserves for resource names ([reserved resource name errors](https://learn.microsoft.com/azure/azure-resource-manager/templates/error-reserved-resource-name)): `MICROSOFT` or `WINDOWS` anywhere, `LOGIN` at the start, or a whole name such as `AZURE` or `OFFICE`. The azd preflight check `reserved_resource_names` applies these rules to the last name segment of every resource that `bicep snapshot` predicts, and warns that the deployment will fail. Private DNS zone names such as `privatelink.database.windows.net` are mandated by Private Link; ARM accepts them, and azd ≥ 1.24.2 skips `Microsoft.Network/privateDnsZones` and its child types in the check. Virtual network links are named after the network, so they do not repeat the zone name.

### 2.3 Tags

- Every resource group and resource: `azd-env-name: <environmentName>` and `solution: smart-shipyard-case11`.
- Deployable services: `azd-service-name: <service>` on `ca-ui` (`ui`), `ca-orchestrator` (`orchestrator`), `ca-solver` (`solver`), `ca-design-agent` (`design-agent`), `ca-partners` (`partners`), `caj-seed-tower` (`data-seed`), `func-tools` (`yard-tools`), `func-commit` (`commit-api`). Each tag value is unique in its resource group. The enclave seeding job has no service tag: azd deploys no image to it (§3.11).
- Entra applications: `tags: ['azd-env-name:<env>', 'solution:smart-shipyard-case11']`.

## 3. Resources

API versions below were type-checked with Bicep 0.48.1. Newer versions may be used if `bicep build` stays clean.

### 3.1 Identities (`Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30`)

One user-assigned identity per agent and service (SEC-02, [09 §2](09-security-and-identity.md#2-identities)). The table lists where each identity is attached.

| Identity | Attached to | Used for |
|---|---|---|
| `id-ui` | `ca-ui` | ACR pull; federated credential of `shipyard-ui` (OBO client assertion) |
| `id-orchestrator` | `ca-orchestrator` (also its ACR pull identity) | Cosmos `proposals`/`runs`/`checkpoints`; MCP; A2A to the enclave; tower `small` model |
| `id-agent-risk` | `ca-orchestrator` | MCP; AI Search; tower `small` and `reasoning` models |
| `id-agent-negotiation` | `ca-orchestrator` | MCP; Key Vault partner keys; Prompt Shields |
| `id-agent-safety` | `ca-orchestrator` | MCP |
| `id-agent-schedule` | `ca-orchestrator` | Solver (no Azure role; identity is used for attribution) |
| `id-solver` | `ca-solver` | ACR pull |
| `id-yard-tools` | `func-tools` | Functions host storage; Cosmos read |
| `id-commit-api` | `func-commit` | Functions host storage; Cosmos write; SQL ledger |
| `id-apim` | `apim` | Backend token for the partner app |
| `id-design-agent` | `ca-design-agent` | ACR pull; enclave storage; enclave model |
| `id-partners` | `ca-partners` | ACR pull |
| `id-seed-tower` | `caj-seed-tower` (tower RG) | ACR pull; Cosmos DB write (seeding); Microsoft Entra administrator of the SQL server (ledger schema and the database user of `id-commit-api`) |
| `id-seed-enclave` | `caj-seed-enclave` (enclave RG) | ACR pull; enclave storage write (seeding) |

### 3.2 Monitoring, registry and Key Vault (tower)

| Resource | Type / API | Settings |
|---|---|---|
| Log Analytics | `Microsoft.OperationalInsights/workspaces@2025-02-01` | `sku: PerGB2018`, `retentionInDays: 30` |
| Application Insights | `Microsoft.Insights/components@2020-02-02` | `kind: web`, `Application_Type: web`, `WorkspaceResourceId: <log>`. Local authentication stays enabled: the connection string is an identifier, not a credential (09 §6). |
| Container registry | `Microsoft.ContainerRegistry/registries@2025-04-01` | `sku: Basic`, `adminUserEnabled: false`, `anonymousPullEnabled: false` |
| Key Vault | `Microsoft.KeyVault/vaults@2024-11-01` | `sku: standard`, `enableRbacAuthorization: true`, `enableSoftDelete: true`, `softDeleteRetentionInDays: 7`, purge protection not set (so `azd down --purge` can purge it), `publicNetworkAccess: SecuredByPerimeter`, member `vault` of `nsp-tower` (§3.10). APIM writes the partner keys through ARM (control plane), which the perimeter does not affect. |

### 3.3 Data services (tower)

**Cosmos DB** (`Microsoft.DocumentDB/databaseAccounts@2025-04-15`):

- `kind: GlobalDocumentDB`, `capabilities: [{ name: 'EnableServerless' }]`, one location (`isZoneRedundant: false`), `consistencyPolicy: Session`.
- `disableLocalAuth: true`, `disableKeyBasedMetadataWriteAccess: true`, `minimalTlsVersion: Tls12`, `publicNetworkAccess: SecuredByPerimeter`; private endpoint `Sql` and member `cosmos` of `nsp-tower` (§3.10).
- SQL database `shipyard`; containers created by Bicep from one array that must equal `store.CONTAINERS` (VAL-U11 parses it). Write it exactly in this form in `cosmos.bicep`:

```bicep
var containers = [
  { name: 'hulls', partitionKey: '/hullId' }
  { name: 'docks', partitionKey: '/dockId' }
  { name: 'blocks', partitionKey: '/hullId' }
  { name: 'activities', partitionKey: '/hullId' }
  { name: 'workPackages', partitionKey: '/hullId' }
  { name: 'contracts', partitionKey: '/contractId' }
  { name: 'subcontractors', partitionKey: '/subcontractorId' }
  { name: 'permits', partitionKey: '/zone' }
  { name: 'welders', partitionKey: '/crew' }
  { name: 'mesProgress', partitionKey: '/hullId' }
  { name: 'scheduleVersions', partitionKey: '/hullId' }
  { name: 'proposals', partitionKey: '/runId' }
  { name: 'runs', partitionKey: '/runId' }
  { name: 'checkpoints', partitionKey: '/workflow_name' }
]
```

Each container: `partitionKey: { paths: [pk], kind: 'Hash', version: 2 }`, default indexing.

**Azure SQL** (`Microsoft.Sql/servers@2023-08-01`, `servers/databases@2023-08-01`):

- Server: `minimalTlsVersion: '1.2'`, `publicNetworkAccess: SecuredByPerimeter`, `administrators: { administratorType: 'ActiveDirectory', azureADOnlyAuthentication: true, login: <id-seed-tower name>, sid: <id-seed-tower client ID>, tenantId: tenant().tenantId, principalType: 'Application' }`. Azure SQL identifies an application, here a managed identity, by its application (client) ID. No SQL login exists (SEC-01).
- Private endpoint `sqlServer` and member `sql` of `nsp-tower` (§3.10); no firewall rule. The commit API connects through the private endpoint, the tower seeding job through the perimeter. Both use the host name `<server>.database.windows.net`, which resolves to the private endpoint inside the tower network.
- Database `shipyard-ledger`: `sku: { name: 'Basic', tier: 'Basic' }`, `maxSizeBytes: 2147483648`, `zoneRedundant: false`. The ledger table and database user are created by the tower seeding job (§3.11, [05 §3](05-data-model-and-mock-data.md#3-ledger-azure-sql)).

**AI Search** (`Microsoft.Search/searchServices@2025-05-01`): `sku: basic`, `replicaCount: 1`, `partitionCount: 1`, `disableLocalAuth: true` (no `authOptions`), `semanticSearch: free`, `publicNetworkAccess: enabled`. The index is created by the hook ([05 §4](05-data-model-and-mock-data.md#4-knowledge-index-azure-ai-search)).

### 3.4 Models (Foundry)

Two Foundry resources, both `Microsoft.CognitiveServices/accounts@2025-06-01`:

| Setting | Tower `ais-tower-<token>` | Enclave `ais-enclave-<token>` |
|---|---|---|
| `kind` / `sku` | `AIServices` / `S0` | `AIServices` / `S0` |
| `identity` | `SystemAssigned` | `SystemAssigned` |
| `properties` | `customSubDomainName: <name>`, `allowProjectManagement: true`, `disableLocalAuth: true`, `publicNetworkAccess: Enabled` | same |
| Project (`accounts/projects@2025-06-01`) | `shipyard-tower` (SystemAssigned identity) | `shipyard-enclave` (SystemAssigned identity) |
| Guardrail (`accounts/raiPolicies@2025-06-01`) | `shipyard-guardrail` | `shipyard-guardrail` |
| Deployments (`accounts/deployments@2025-06-01`) | `reasoning`, `small` | `small` |
| Project connection (`accounts/projects/connections@2025-06-01`) | `shipyard-search`: `category: CognitiveSearch`, `target: https://<search>.search.windows.net`, `authType: AAD`, `isSharedToAll: true`, `metadata: { ApiType: 'Azure', ResourceId: <search id>, location: <location> }` | — |

Model deployments:

| Deployment | Account | Model (`format: OpenAI`) | SKU | Capacity (K TPM) | Used by |
|---|---|---|---|---|---|
| `reasoning` | tower | `gpt-6.1-sol`, version `2026-09-29` | `GlobalStandard` | 10 | Decision briefing (risk) |
| `small` | tower | `gpt-6-luna`, version `2026-09-22` | `GlobalStandard` | 30 | Option narratives (risk), run summary (orchestrator), warm-up |
| `small` | enclave | `gpt-6-luna`, version `2026-09-22` | `GlobalStandard` | 10 | Enclave change summary (design agent) |

- Every deployment sets `versionUpgradeOption: 'NoAutoUpgrade'` and `raiPolicyName: 'shipyard-guardrail'`.
- Deployments of one account are serialised (`@batchSize(1)`) and depend on the guardrail policy.
- Model names, versions, SKU and capacities are parameters (§2.1). `preprovision.py` checks the region's model catalogue and quota before Bicep runs (NFR-08, §10.2).

Guardrail policy `shipyard-guardrail` (SEC-07, ADR-13 step 5):

- `basePolicyName: 'Microsoft.DefaultV2'`; `mode` not set (synchronous filtering).
- `contentFilters`:
  - `Hate`, `Sexual`, `Violence`, `Selfharm`: `severityThreshold: 'Medium'`, `blocking: true`, `enabled: true`, once with `source: 'Prompt'` and once with `source: 'Completion'`.
  - `Jailbreak` and `Indirect Attack`: `blocking: true`, `enabled: true`, `source: 'Prompt'` (binary filters, no threshold).

Derived endpoints (outputs and settings):

- `AZURE_OPENAI_ENDPOINT` = `https://<account>.openai.azure.com/`
- `CONTENT_SAFETY_ENDPOINT` = `https://<account>.cognitiveservices.azure.com/` (the AI Services endpoint also serves Prompt Shields)
- `FOUNDRY_PROJECT_ENDPOINT` = `https://<account>.services.ai.azure.com/api/projects/shipyard-tower`

### 3.5 Container Apps

**Environments** (`Microsoft.App/managedEnvironments@2025-01-01`), one per resource group:

- `workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]`, `zoneRedundant: false`.
- No `vnetConfiguration`: no environment joins a virtual network, because a network-integrated environment creates a public IP for outbound traffic (§3.10). The apps and jobs reach Cosmos DB, SQL, Key Vault and the enclave storage with their managed identities through the network security perimeters.
- `appLogsConfiguration: { destination: 'log-analytics', logAnalyticsConfiguration: { customerId: <log customerId>, sharedKey: <log primarySharedKey> } }`.
  - The enclave and partner modules reference the tower workspace as an `existing` resource with `scope: resourceGroup(<tower RG>)` and call `listKeys()` there. The key is never an output.

**Apps** (`Microsoft.App/containerApps@2025-01-01`):

| App | RG | Ingress | Target port | CPU / memory | Replicas | Identities (pull identity first) |
|---|---|---|---|---|---|---|
| `ca-ui` | tower | external | 8000 | 0.5 / 1Gi | 1–1 | `id-ui` |
| `ca-orchestrator` | tower | **internal** | 8088 | 1.0 / 2Gi | 1–1 | `id-orchestrator`, `id-agent-risk`, `id-agent-negotiation`, `id-agent-safety`, `id-agent-schedule` |
| `ca-solver` | tower | **internal** | 8083 | 1.0 / 2Gi | 1–1 | `id-solver` |
| `ca-design-agent` | enclave | external | 8081 | 0.5 / 1Gi | 1–1 | `id-design-agent` |
| `ca-partners` | partners | external | 8082 | 0.25 / 0.5Gi | 1–1 | `id-partners` |

Common settings:

- `workloadProfileName: 'Consumption'` and `activeRevisionsMode: 'Single'`.
- `ingress: { external, targetPort, transport: 'auto', allowInsecure: false }`.
- `registries: [{ server: <acr loginServer>, identity: <pull identity resource ID> }]`.
- One container named `main`. Env vars are listed in §7, and no secrets are used.
- `minReplicas: 1` keeps the demo warm (NFR-04). `maxReplicas: 1` keeps in-memory SSE streams on one replica (ADR-02).

**Image upsert pattern** (azd convention):

- When `<service>Exists` is `false`, the container image is `mcr.microsoft.com/azuredocs/containerapps-helloworld:latest`.
- When it is `true`, a `fetch`-style module reads the existing app (`existing` resource) and keeps `properties.template.containers[0].image`. Re-provisioning therefore never reverts a deployed image (DEP-04).
- `azd deploy` replaces the image with `<acr>/<project>/<service>-<env>:azd-deploy-<timestamp>`.

**Internal URLs:** `SOLVER_URL` and `ORCHESTRATOR_URL` are `https://<app>.internal.<environment defaultDomain>`. They are reachable only from apps in the tower environment (SEC-09).

**Public URLs:** `https://<app>.<environment defaultDomain>`. These are computed from the environment's `defaultDomain`, so the Entra SPA redirect URI and `PUBLIC_BASE_URL` can be set before the app exists.

**Partner Easy Auth** (`Microsoft.App/containerApps/authConfigs@2025-01-01`, name `current`, on `ca-partners`):

```bicep
properties: {
  platform: { enabled: true }
  globalValidation: { unauthenticatedClientAction: 'Return401', excludedPaths: [ '/healthz' ] }
  identityProviders: {
    azureActiveDirectory: {
      enabled: true
      registration: {
        clientId: <shipyard-partners client ID>
        openIdIssuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
      }
      validation: {
        allowedAudiences: [ <shipyard-partners identifier URI> ]   // the client ID is always accepted as well
        defaultAuthorizationPolicy: { allowedApplications: [ <id-apim client ID> ] }
      }
    }
  }
}
```

### 3.6 Function apps (Flex Consumption)

The `function-app.bicep` module is used twice: `func-tools` (yard-tools, C10) and `func-commit` (commit-api, C11). Each app has its own plan, because a Flex Consumption plan hosts one app.

| Resource | Type / API | Settings |
|---|---|---|
| Storage `st<token>` | `Microsoft.Storage/storageAccounts@2025-01-01` | `StorageV2`, `Standard_LRS`, `allowSharedKeyAccess: false`, `allowBlobPublicAccess: false`, `minimumTlsVersion: TLS1_2`, `defaultToOAuthAuthentication: true`, `publicNetworkAccess: Disabled`, `networkAcls: { defaultAction: 'Deny', bypass: 'None' }`; blob containers `deploy-yard-tools`, `deploy-commit-api`; private endpoints `blob`, `queue`, `table` (§3.10) |
| Plan | `Microsoft.Web/serverfarms@2024-04-01` | `sku: { name: 'FC1', tier: 'FlexConsumption' }`, `kind: 'functionapp'`, `properties: { reserved: true }` |
| Site | `Microsoft.Web/sites@2024-04-01` | `kind: 'functionapp,linux'`, `httpsOnly: true`, user-assigned identity (`id-yard-tools` / `id-commit-api`), `virtualNetworkSubnetId: <snet-functions>` (§3.10), `siteConfig: { minTlsVersion: '1.2' }` |

`functionAppConfig`:

```bicep
functionAppConfig: {
  deployment: {
    storage: {
      type: 'blobContainer'
      value: '${storage.properties.primaryEndpoints.blob}deploy-yard-tools'   // or deploy-commit-api
      authentication: { type: 'UserAssignedIdentity', userAssignedIdentityResourceId: <identity id> }
    }
  }
  runtime: { name: 'python', version: '3.12' }
  scaleAndConcurrency: {
    instanceMemoryMB: 2048
    maximumInstanceCount: 40
    alwaysReady: [ { name: 'http', instanceCount: 1 } ]
  }
}
```

**Identity-based host settings** (app settings of both apps; no connection strings, SEC-01):

| Setting | Value |
|---|---|
| `AzureWebJobsStorage__accountName` | `st<token>` |
| `AzureWebJobsStorage__credential` | `managedidentity` |
| `AzureWebJobsStorage__clientId` | client ID of the app's identity |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | Application Insights connection string |

- Do **not** set `FUNCTIONS_WORKER_RUNTIME` or `FUNCTIONS_EXTENSION_VERSION`. Flex Consumption rejects them; the runtime comes from `functionAppConfig.runtime`.
- The function identity needs *Storage Blob Data Owner*, *Storage Queue Data Contributor* and *Storage Table Data Contributor* on `st<token>` (§4). Blob Data Owner also covers reading the deployment package.
- Always ready: one instance of the `http` group per app (NFR-04). Each app also exposes the anonymous `GET /api/health` HTTP function, so the `http` group always exists.
- Whether MCP tool triggers share the `http` group is not documented. Warm-up calls MCP `initialize` + `list_tools` (06 §3), so the first tool call of a run is warm either way.

**Yard-tools Easy Auth** (`Microsoft.Web/sites/config@2024-04-01`, name `authsettingsV2`, on `func-tools` only):

```bicep
properties: {
  platform: { enabled: true }
  globalValidation: { requireAuthentication: true, unauthenticatedClientAction: 'Return401', excludedPaths: [ '/api/health' ] }
  httpSettings: { requireHttps: true }
  identityProviders: {
    azureActiveDirectory: {
      enabled: true
      registration: {
        clientId: <shipyard-tools client ID>
        openIdIssuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
      }
      validation: {
        allowedAudiences: [ <shipyard-tools identifier URI> ]
        defaultAuthorizationPolicy: { allowedApplications: [ <client IDs of id-orchestrator, id-agent-risk, id-agent-safety, id-agent-negotiation> ] }
      }
    }
  }
}
```

The commit API has **no** Easy Auth: it validates delegated tokens in code (06 §7). Its HTTP functions use `auth_level=ANONYMOUS`.

### 3.7 API Management (tower)

| Resource | Type / API | Settings |
|---|---|---|
| Service | `Microsoft.ApiManagement/service@2024-05-01` | `sku: { name: 'BasicV2', capacity: 1 }`, `identity: UserAssigned (id-apim)`, `publisherEmail: apimPublisherEmail`, `publisherName: 'Smart Shipyard demo'` |
| Logger `appinsights` | `service/loggers@2024-05-01` | `loggerType: 'applicationInsights'`, `resourceId: <appi id>`, `credentials: { connectionString: <appi connection string> }`, `isBuffered: false` |
| APIs (×3) | `service/apis@2024-05-01` | names `partner-welding`, `partner-painting`, `partner-outfitting`; `path: 'partners/<persona>'`; `protocols: ['https']`; `apiType: 'http'`; `serviceUrl: 'https://<partners fqdn>/<persona>'`; `subscriptionRequired: true`; `subscriptionKeyParameterNames: { header: 'Ocp-Apim-Subscription-Key', query: 'subscription-key' }` |
| Operations (×2 per API) | `service/apis/operations@2024-05-01` | `send-message`: `POST /`; `get-agent-card`: `GET /.well-known/agent-card.json` |
| Operation policies | `service/apis/operations/policies@2024-05-01` | name `policy`, `format: 'rawxml'`, value from the templates (§8) |
| API diagnostics | `service/apis/diagnostics@2024-05-01` | name `applicationinsights`: `loggerId`, `alwaysLog: 'allErrors'`, `httpCorrelationProtocol: 'W3C'`, `verbosity: 'information'`, `sampling: fixed 100 %`, frontend/backend request and response `body: { bytes: 4096 }` |
| Products (×3) | `service/products@2024-05-01` | names `partner-<persona>`; `subscriptionRequired: true`, `approvalRequired: false`, `state: 'published'`; linked to their API (`products/apis`) |
| Subscriptions (×3) | `service/subscriptions@2024-05-01` | names `partner-<persona>`; `scope: <product id>`, `state: 'active'`, `allowTracing: false` |
| Key Vault secrets (×3) | `Microsoft.KeyVault/vaults/secrets@2024-11-01` | `partner-key-<persona>` = `<subscription>.listSecrets().primaryKey`; created inside `apim.bicep` (existing vault) so no key passes through a module output |

`PARTNER_GATEWAY_URL` = `<apim gatewayUrl>/partners`.

### 3.8 Enclave resource group

| Resource | Settings |
|---|---|
| Storage `stenc<token>` (`Microsoft.Storage/storageAccounts@2025-01-01`) | `StorageV2`, `Standard_LRS`, `allowSharedKeyAccess: false`, `allowBlobPublicAccess: false`, `minimumTlsVersion: TLS1_2`, `publicNetworkAccess: SecuredByPerimeter`; blob containers `change-orders`, `design-extracts`, `reference`, `impact-summaries`; member `storage` of `nsp-enclave` (§3.10) |
| Perimeter `nsp-enclave-<token>` | §3.10 |
| Foundry `ais-enclave-<token>` | §3.4 |
| Environment `cae-enclave-<token>` and app `ca-design-agent-<token>` | §3.5 |
| Job `caj-seed-enclave-<token>` | §3.11 |
| Identities `id-design-agent-<token>`, `id-seed-enclave-<token>` | §3.1 |

No identity outside the enclave RG has a role on the enclave storage or model, and the deployer has none either: the enclave seeding job uploads the documents (SEC-05). The enclave storage belongs to its own perimeter, separate from the tower perimeter (SEC-10).

### 3.9 Partner resource group

Environment `cae-partners-<token>`, app `ca-partners-<token>` with Easy Auth (§3.5), identity `id-partners-<token>`. The partner app has no Azure role besides `AcrPull` on the tower registry.

### 3.10 Networking

Cosmos DB, the SQL server, Key Vault and both storage accounts have **no open public endpoint** (SEC-10, [ADR-16](04-architecture-decisions.md#adr-16)). Tenants often enforce this with Azure Policy, for example a *Modify* policy that sets `publicNetworkAccess` to `Disabled` unless it is `Disabled` or `SecuredByPerimeter`. Many of them also make public IP addresses unusable, for example with an *Append* policy that adds IP tags, which need the approval-gated subscription feature `Microsoft.Network/AllowBringYourOwnPublicIpAddress`. The template therefore uses two mechanisms, and neither creates a public IP:

- **Private endpoints for the function apps.** Flex Consumption virtual network integration routes the outbound traffic of `func-tools` and `func-commit` into the tower network, where private endpoints serve the Functions host storage, Cosmos DB and SQL.
- **Network security perimeters for the Container Apps.** No Container Apps environment joins a network, because a network-integrated environment creates a public IP for outbound traffic in its managed resource group (`ME_…`). Instead, Cosmos DB, SQL, Key Vault and the enclave storage set `publicNetworkAccess: SecuredByPerimeter` and are associated in enforced mode with a perimeter whose only inbound rule admits callers that authenticate with a managed identity of this subscription.

#### Access paths

| Resource | `publicNetworkAccess` | Private endpoints | Perimeter | Callers |
|---|---|---|---|---|
| `st<token>` | `Disabled` | `blob`, `queue`, `table` | — | `func-tools`, `func-commit` (Functions host, deployment package) through the endpoints |
| `cosmos-<token>` | `SecuredByPerimeter` | `Sql` | `nsp-tower-<token>` | `func-tools`, `func-commit` through the endpoint; `ca-orchestrator` and `caj-seed-tower` through the perimeter |
| `sql-<token>` | `SecuredByPerimeter` | `sqlServer` | `nsp-tower-<token>` | `func-commit` through the endpoint; `caj-seed-tower` through the perimeter |
| `kv-<token>` | `SecuredByPerimeter` | — | `nsp-tower-<token>` | `ca-orchestrator` (negotiation agent) through the perimeter |
| `stenc<token>` | `SecuredByPerimeter` | — | `nsp-enclave-<token>` | `ca-design-agent` and `caj-seed-enclave` through the perimeter |

#### Virtual network

`Microsoft.Network/virtualNetworks@2024-05-01` in the tower resource group, subnets declared inline with `privateEndpointNetworkPolicies: 'Disabled'`:

| Network | Address space | Subnets (delegation) | Used by |
|---|---|---|---|
| `vnet-tower-<token>` | `10.10.0.0/16` | `snet-functions` `10.10.0.0/26` (`Microsoft.App/environments`), `snet-private-endpoints` `10.10.1.0/26` | `func-tools` and `func-commit` (virtual network integration); the private endpoints |

- A Flex Consumption subnet is delegated to `Microsoft.App/environments`, is at least `/27` (`/26` for several apps) and can't be shared with private endpoints. The two function apps share `snet-functions`.
- An app joins the subnet through the subnet's service association link (`legionservicelink`) and holds the link's lease while it joins. `func-commit` is therefore deployed after `func-tools` (`dependsOn`): concurrent joins fail with `Conflict` "Failed to acquire ServiceAssociationLinkLease".
- The enclave has no network. No function app uses its storage, so the storage needs no private endpoint.

#### Private DNS zones

`Microsoft.Network/privateDnsZones@2024-06-01` (location `global`) in the tower resource group, each linked to the tower network (`virtualNetworkLinks`, named after the network, `registrationEnabled: false`). Each private endpoint (`Microsoft.Network/privateEndpoints@2024-05-01`, name `pe-<resource name>-<sub-resource>`, in `snet-private-endpoints`) has a `privateDnsZoneGroups` entry `default` that registers its address in the zone of its sub-resource. Zone names use `environment().suffixes` where a suffix exists.

| Sub-resource | Private DNS zone |
|---|---|
| `blob` | `privatelink.blob.core.windows.net` |
| `queue` | `privatelink.queue.core.windows.net` |
| `table` | `privatelink.table.core.windows.net` |
| `Sql` (Cosmos DB) | `privatelink.documents.azure.com` |
| `sqlServer` | `privatelink.database.windows.net` |

#### Network security perimeters

`Microsoft.Network/networkSecurityPerimeters@2025-01-01` (module `network-perimeter.bicep`) with the child resources `profiles` (`data`), `profiles/accessRules` (`subscription`: `direction: 'Inbound'`, `subscriptions: [{ id: subscription().id }]`) and `resourceAssociations` (one per member: `privateLinkResource: { id }`, `profile: { id }`, `accessMode: 'Enforced'`, deployed one at a time with `@batchSize(1)`). Child resources have no `location`.

| Perimeter | Resource group | Members (association) | Inbound access |
|---|---|---|---|
| `nsp-tower-<token>` | tower | `cosmos-<token>` (`cosmos`), `sql-<token>` (`sql`), `kv-<token>` (`vault`) | Managed identities of this subscription |
| `nsp-enclave-<token>` | enclave | `stenc<token>` (`storage`) | Managed identities of this subscription |

- An enforced association denies all public traffic that no rule admits. Cosmos DB, Key Vault and Storage answer HTTP 403 ("not authorized by network security perimeter"); SQL answers login error 42118. The deployer's user account is denied.
- The subscription rule admits requests that authenticate with a managed identity (system- or user-assigned) of this subscription. Azure RBAC (§4) still decides what each identity may do.
- Traffic through a private endpoint needs no rule: the function apps reach the associated Cosmos DB and SQL through their endpoints.
- The tower and the enclave have separate perimeters; no tower identity has a role on the enclave storage (SEC-05).
- Network security perimeter support is generally available for Storage and Key Vault and in public preview for Cosmos DB and Azure SQL Database (§12). It needs no feature registration.

#### Rules

- `st<token>` sets `publicNetworkAccess: Disabled` and `networkAcls: { defaultAction: 'Deny', bypass: 'None' }`: only its private endpoints reach it. No SQL firewall rule exists.
- Clients keep the public host names (`<account>.documents.azure.com`, `<server>.database.windows.net`, `<vault>.vault.azure.net`, `<account>.blob.core.windows.net`). Inside the tower network they resolve to the private endpoint, elsewhere to the public endpoint that the perimeter guards. No setting or code changes.
- Flex Consumption routes all outbound traffic of the function apps through `snet-functions`. The deployment package is uploaded by the platform, so `azd deploy` (remote build) works with the private host storage.
- No Container Apps environment has a `vnetConfiguration` (§3.5). Private endpoints, perimeters and Flex Consumption virtual network integration create no public IP, so the template creates none.
- Unchanged public endpoints: AI Search, the Foundry resources, Container Registry, API Management, Application Insights and the external container apps and function apps. All of them authenticate every caller (Entra ID, Easy Auth, APIM subscription keys).
- Control-plane writes are unaffected by the perimeters and private endpoints: Bicep creates Cosmos DB containers, the SQL database, blob containers and role assignments, and APIM writes the partner keys to Key Vault, all through ARM. Re-running `azd provision` therefore works with enforced associations.
- The deployer has no network path to Cosmos DB, SQL, Key Vault or the enclave storage, and no data-plane role on them. The data seeding jobs (§3.11) seed them with their managed identities.

### 3.11 Data seeding jobs

Component C23, code `src/data_seed` (package `shipyard_seed`), azd service `data-seed`. Two manually triggered Container Apps jobs seed the private data services with their managed identities, which the network security perimeters admit (DATA-01, SEC-10):

| Setting | Tower job `caj-seed-tower-<token>` | Enclave job `caj-seed-enclave-<token>` |
|---|---|---|
| Resource | `Microsoft.App/jobs@2025-01-01`: `triggerType: 'Manual'`, `manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }`, `replicaTimeout: 1800`, `replicaRetryLimit: 0`, workload profile `Consumption`, one container `main` (0.5 vCPU / 1Gi) | same |
| Environment | `cae-tower` | `cae-enclave` |
| Identity (also pulls the image) | `id-seed-tower` | `id-seed-enclave` |
| Image | Deployed by azd (`azd-service-name: data-seed`). Image upsert: `SERVICE_DATA_SEED_RESOURCE_EXISTS` keeps the deployed image; the placeholder is `mcr.microsoft.com/k8se/quickstart-jobs:latest` | Placeholder; the postdeploy hook starts each execution with the deployed data-seed image |
| Steps | 1. Cosmos DB: `store.reseed()` of the operational containers from `data/seed` (in the image). 2. SQL: `data/sql/001_ledger.sql`, then the database user of `id-commit-api` and its grants ([05 §3](05-data-model-and-mock-data.md#3-ledger-azure-sql)) | Upload of the enclave documents that the hook passes, `overwrite=True` |
| Roles | Cosmos DB Built-in Data Contributor on `/dbs/shipyard` (R04); Microsoft Entra administrator of the SQL server (§3.3); AcrPull (R01) | Storage Blob Data Contributor on `stenc<token>` (R17); AcrPull on the tower registry (R01, cross-RG) |

- **Image.** `src/data_seed/Dockerfile` (build context: repository root) is `python:3.12-slim` plus `libltdl7 libkrb5-3 libgssapi-krb5-2` for `mssql-python`. It copies `src/shared/shipyard_common`, `src/data_seed/shipyard_seed`, `data/seed` and `data/sql`, never `data/enclave` (SEC-05). `CMD ["python", "-m", "shipyard_seed"]`; `SEED_TARGET` selects the steps.
- **Enclave documents.** The client-confidential files of `data/enclave` never enter an image, a build context or a log. The postdeploy hook (§10.2) reads them on the deployer's machine and passes them to one execution of the enclave job in the environment variable `SEED_ENCLAVE_DOCUMENTS`: base64 of gzip-compressed JSON `{ "version": 1, "documents": [{ "container", "blob", "contentType", "data" (base64) }] }`, at most 96 KiB. Both sides accept only the containers `change-orders`, `design-extracts` and `reference` and blob names made of plain relative path segments. The value is part of the execution's template in the enclave resource group, so only principals with read access to that group can see it.
- **Retries.** Each step retries HTTP 401/403, SQL login failures 18456 and 42118 (perimeter) and database unavailable 40613 with exponential backoff (10 s to 60 s) for up to **10 minutes**, because data-plane role assignments, perimeter associations and the SQL administrator take effect with a delay. Each step logs one line `[seed] <step>: <result>`; a failed step makes the execution fail.
- **Idempotency.** Cosmos DB is restored to the baseline (`replace_all`, like the demo reset; ledger rows, proposals and runs are kept), the DDL is guarded by `IF NOT EXISTS`, the database user is created or re-created (stale SID) and the blobs are overwritten. Every `azd deploy` of `data-seed` runs it again; re-run it alone with `azd hooks run postdeploy --service data-seed`.

## 4. Role assignments (RBAC matrix)

Azure RBAC assignments use `Microsoft.Authorization/roleAssignments@2022-04-01` with `name: guid(<scope id>, <principal id>, <role id>)` and an explicit `principalType` (`ServicePrincipal` for managed identities, `principalType` parameter for the deployer).

| # | Principal | Role (definition ID) | Scope |
|---|---|---|---|
| R01 | `id-ui`, `id-orchestrator`, `id-solver`, `id-seed-tower`, `id-design-agent`, `id-seed-enclave`, `id-partners` | AcrPull (`7f951dda-4ed3-4680-a7ca-43fe172d538d`) | registry (cross-RG for the enclave and partner identities) |
| R02 | deployer | AcrPush (`8311e382-0749-4cb8-b61a-304f252e45ec`) | registry |
| R03 | `id-orchestrator` | Cosmos DB Built-in Data Contributor (`00000000-0000-0000-0000-000000000002`) | `/dbs/shipyard/colls/proposals`, `/colls/runs`, `/colls/checkpoints` (three assignments) |
| R04 | `id-commit-api`, `id-seed-tower` | Cosmos DB Built-in Data Contributor | `/dbs/shipyard` |
| R05 | `id-yard-tools` | Cosmos DB Built-in Data Reader (`00000000-0000-0000-0000-000000000001`) | `/dbs/shipyard` |
| R06 | `id-agent-risk` | Search Index Data Reader (`1407120a-92aa-4202-b7e9-c0e197c71c8f`) | search service |
| R07 | deployer | Search Index Data Contributor (`8ebe5a00-799e-43f5-93ac-243d3dce84a7`), Search Service Contributor (`7ca78c08-252a-4471-8644-bb5ff32d4ba0`) | search service |
| R08 | tower Foundry project identity | Search Index Data Reader, Search Service Contributor | search service |
| R09 | `id-agent-risk`, `id-orchestrator`, deployer | Cognitive Services OpenAI User (`5e0bd9bd-7b93-4f28-af87-19fc36ad61bd`) | tower Foundry resource |
| R10 | `id-agent-negotiation` | Cognitive Services User (`a97b65f3-24c7-4388-baec-2e87135dc908`) | tower Foundry resource (Prompt Shields) |
| R11 | deployer | Azure AI User (`53ca6127-db72-4b80-b1b0-d745d6d5456d`) | tower Foundry resource (portal, evaluations) |
| R12 | `id-design-agent` | Cognitive Services OpenAI User | enclave Foundry resource |
| R13 | `id-agent-negotiation` | Key Vault Secrets User (`4633458b-17de-408a-b874-0445c86b69e6`) | Key Vault |
| R14 | `id-yard-tools`, `id-commit-api` | Storage Blob Data Owner (`b7e6dc6d-f1e8-4753-8033-0f276bb0955b`), Storage Queue Data Contributor (`974c5e8b-45b9-4653-ba55-5f855dd0fb88`), Storage Table Data Contributor (`0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3`) | `st<token>` |
| R15 | `id-design-agent` | Storage Blob Data Reader (`2a2b9908-6ea1-4ae2-8e65-a410df84e7d1`) | `stenc<token>` |
| R16 | `id-design-agent` | Storage Blob Data Contributor (`ba92f5b4-2d11-453d-a403-e96b0029c9fe`) | container `impact-summaries` only |
| R17 | `id-seed-enclave` | Storage Blob Data Contributor | `stenc<token>` (seeding) |

Cosmos DB data-plane assignments use `Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2025-04-15`:

- `roleDefinitionId` = `<account id>/sqlRoleDefinitions/<id>`.
- `scope` = `<account id>/dbs/shipyard[/colls/<name>]`.
- `name` = `guid(<scope>, <principal>, <role>)`.

SQL database permissions are not ARM resources. `id-seed-tower` is the Microsoft Entra administrator of the SQL server (§3.3); the tower seeding job uses it to create the ledger table and the database user of `id-commit-api` (§3.11).

Microsoft Entra app-role assignments (`Microsoft.Graph/appRoleAssignedTo@v1.0`, §5):

| # | Principal (service principal of) | Application | App role |
|---|---|---|---|
| G01 | `id-orchestrator` | `shipyard-enclave` | `Impact.Read` |
| G02 | `id-orchestrator`, `id-agent-risk`, `id-agent-safety`, `id-agent-negotiation` | `shipyard-tools` | `Tools.Read` |
| G03 | `id-apim` | `shipyard-partners` | `Partner.Invoke` |
| G04 | deployer (only when `principalType` = `User`) | `shipyard-ui` and `shipyard-api` | `Planner`, `SafetyOfficer` |

Explicitly **absent** (verified by VAL-C02):

- No agent identity has a Cosmos DB role.
- No identity except `id-commit-api` has a SQL user. `id-seed-tower` is the server administrator and is attached only to the tower seeding job.
- No identity other than `id-design-agent` and `id-seed-enclave` (upload only) has a role on the enclave storage, and no identity other than `id-design-agent` has one on the enclave model.
- The deployer has no data-plane role on Cosmos DB, the SQL database or the enclave storage (SEC-10).
- `id-agent-schedule` has no role at all.

## 5. Entra applications

Created by `infra/modules/identity/entra-apps.bicep` with the Microsoft Graph Bicep extension when `entraMode=create` ([ADR-10](04-architecture-decisions.md#adr-10)). Resource types: `Microsoft.Graph/applications@v1.0`, `Microsoft.Graph/servicePrincipals@v1.0`, `Microsoft.Graph/applications/federatedIdentityCredentials@v1.0`, `Microsoft.Graph/appRoleAssignedTo@v1.0` and optionally `Microsoft.Graph/oauth2PermissionGrants@v1.0`.

### 5.1 Common settings

- `uniqueName: 'shipyard-<x>-<token>'` (idempotency key) and `displayName: 'shipyard-<x> (<env>)'`.
- `signInAudience: 'AzureADMyOrg'`.
- `identifierUris: ['api://shipyard-<x>-<token>']`. This is the deterministic URI pattern of the Azure Functions MCP samples, needed because an application cannot reference its own `appId` in the same declaration.
- `api.requestedAccessTokenVersion: 2`. Issued tokens therefore carry `iss = https://login.microsoftonline.com/<tenant>/v2.0` and `aud = <client ID>`. Validators accept both the identifier URI and the client ID (06 §1.5).
- Scope and app-role IDs are deterministic: `guid('<uniqueName>', 'scope|role', '<value>')`.
- Each application gets a service principal (`servicePrincipals` with `appId: <app>.appId`) with `appRoleAssignmentRequired: true`. Only assigned users and identities can obtain tokens.

Notation in the other documents: `api://<shipyard-x>` = the identifier URI above; `<shipyard-x client ID>` = `appId`.

### 5.2 Applications

| Application | Delegated scopes (`oauth2PermissionScopes`, `type: User`) | App roles (`allowedMemberTypes`) | Other settings |
|---|---|---|---|
| `shipyard-ui` | `user_impersonation` | `Planner`, `SafetyOfficer` (`User`) | `spa.redirectUris: ['https://<ui fqdn>/', 'http://localhost:8000/']`; `publicClient.redirectUris: ['http://localhost']` and `isFallbackPublicClient: true` (for `scripts/rehearse.py`, 10 §5); `requiredResourceAccess`: Microsoft Graph `User.Read` (`e1fe6dd8-ba31-4d61-89e7-88639da4683d`) and `shipyard-api` scopes; federated credential (§5.3) |
| `shipyard-api` | `Schedule.Commit`, `Permit.Issue` | `Planner`, `SafetyOfficer` (`User`) | `api.preAuthorizedApplications: [{ appId: <shipyard-ui appId>, delegatedPermissionIds: [<Schedule.Commit id>, <Permit.Issue id>] }]` |
| `shipyard-enclave` | — | `Impact.Read` (`Application`) | — |
| `shipyard-tools` | — | `Tools.Read` (`Application`) | — |
| `shipyard-partners` | — | `Partner.Invoke` (`Application`) | — |

- People's roles are defined on both `shipyard-ui` and `shipyard-api`. The BFF checks the roles in the UI token, and the Commit API checks the roles in the OBO token (06 §1.5).
- The deployer receives `Planner` and `SafetyOfficer` on both applications (G04).
- Other presenters are assigned in the portal (*Enterprise applications → shipyard-ui / shipyard-api → Users and groups*, [11 §7](11-deployment.md#7-add-presenters-and-roles)).

### 5.3 Federated identity credential (OBO without a secret)

On `shipyard-ui` (`applications/federatedIdentityCredentials`, `name: '<ui uniqueName>/id-ui'`):

| Property | Value |
|---|---|
| `issuer` | `${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0` |
| `subject` | principal (object) ID of `id-ui` |
| `audiences` | `['api://AzureADTokenExchange']` |

The BFF uses the `id-ui` token for `api://AzureADTokenExchange/.default` as the client assertion of the confidential client `shipyard-ui` (06 §4.2, ADR-07).

### 5.4 Consent

- **SPA sign-in.** The user consents to `user_impersonation`, `openid`, `profile` and `User.Read` on first sign-in. This is allowed when the tenant permits user consent for these permissions.
- **OBO.** `shipyard-api` pre-authorises `shipyard-ui` for both scopes, so the OBO exchange does not need interactive consent.
- **`grantAdminConsent=true`.** Creates `oauth2PermissionGrants` with `consentType: 'AllPrincipals'`:
  - `clientId` = `shipyard-ui` service principal, `resourceId` = `shipyard-api` service principal, `scope: 'Schedule.Commit Permit.Issue'`;
  - `clientId` = `shipyard-ui` service principal, `resourceId` = its own service principal, `scope: 'user_impersonation'`;
  - `clientId` = `shipyard-ui` service principal, `resourceId` = the Microsoft Graph service principal, `scope: 'User.Read'`.
  
  Use it when user consent is disabled in the tenant. It requires a Privileged Role Administrator or Cloud Application Administrator. If OBO fails with `AADSTS65001` (consent required), re-provision with `GRANT_ADMIN_CONSENT=true` ([11 §8](11-deployment.md#8-troubleshooting)).

### 5.5 Deployer permissions

- `entraMode=create` requires the deployer to be allowed to create applications: tenant setting *Users can register applications*, or the *Application Developer* role.
- The deployer becomes the owner of the applications it creates. This is the Graph default when a user creates an application.
- Re-provisioning updates the applications in place (idempotent by `uniqueName`).

## 6. `entraMode=existing`

For tenants where the deployer cannot create applications. Bicep then creates **no** Graph resources. It reads client IDs and identifier URIs from the `existing*` parameters (§2.1) and wires them into Easy Auth and app settings exactly as in `create` mode. `preprovision.py` fails if any of the ten values is empty.

An administrator prepares the five applications **before** `azd provision`, with the scopes, app roles, `requestedAccessTokenVersion: 2`, SPA/public-client settings and pre-authorisation of §5.2. The administrator also needs these values **after** the first `azd provision`:

1. Federated credential on `shipyard-ui` (§5.3) with the subject = `ID_UI_PRINCIPAL_ID` output.
2. App-role assignments G01–G03 for the service principals listed in the outputs `ORCHESTRATOR_PRINCIPAL_ID`, `RISK_PRINCIPAL_ID`, `SAFETY_PRINCIPAL_ID`, `NEGOTIATION_PRINCIPAL_ID`, `APIM_PRINCIPAL_ID`.
3. G04 for the presenters.
4. SPA redirect URI = `UI_URL` output.

`postprovision.py` prints this checklist with the concrete IDs when `ENTRA_MODE=existing`. `postdown.py` never deletes applications in this mode.

## 7. Service configuration

Values come from Bicep. The variable meanings are in [06 §9](06-interfaces.md#9-configuration). Every service also gets `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_TENANT_ID` and `AZURE_CLIENT_ID` (client ID of the service's own identity; for the Orchestrator `id-orchestrator`).

| Service | Additional environment variables / app settings |
|---|---|
| `ui` | `AUTH_MODE=entra`, `DATA_BACKEND=azure`, `API_AUDIENCE=<ui URI>,<ui client ID>`, `UI_CLIENT_ID`, `UI_APP_ID_URI`, `API_CLIENT_ID`, `API_APP_ID_URI`, `ORCHESTRATOR_URL`, `COMMIT_API_URL` |
| `orchestrator` | `LLM_MODE=<llmMode>`, `DATA_BACKEND=azure`, `ORCHESTRATOR_CLIENT_ID`, `RISK_CLIENT_ID`, `NEGOTIATION_CLIENT_ID`, `SAFETY_CLIENT_ID`, `SCHEDULE_CLIENT_ID`, `COSMOS_ENDPOINT`, `COSMOS_DATABASE=shipyard`, `SEARCH_ENDPOINT`, `SEARCH_INDEX=shipyard-knowledge`, `AZURE_OPENAI_ENDPOINT` (tower), `SMALL_MODEL_DEPLOYMENT=small`, `REASONING_MODEL_DEPLOYMENT=reasoning`, `LLM_TIMEOUT_SECONDS=20`, `CONTENT_SAFETY_ENDPOINT` (tower), `FOUNDRY_PROJECT_ENDPOINT`, `DESIGN_AGENT_URL=https://<design-agent fqdn>/`, `DESIGN_AGENT_AUDIENCE=<enclave URI>`, `PARTNER_GATEWAY_URL`, `KEY_VAULT_URI`, `SOLVER_URL`, `YARD_TOOLS_MCP_URL=https://<func-tools host>/runtime/webhooks/mcp`, `YARD_TOOLS_AUDIENCE=<tools URI>`, `COMMIT_API_URL` |
| `solver` | — |
| `design-agent` | `AUTH_MODE=entra`, `LLM_MODE=<llmMode>`, `DATA_BACKEND=azure`, `API_AUDIENCE=<enclave URI>,<enclave client ID>`, `ALLOWED_CLIENT_IDS=<id-orchestrator client ID>`, `ENCLAVE_BLOB_ENDPOINT`, `AZURE_OPENAI_ENDPOINT` (enclave), `SMALL_MODEL_DEPLOYMENT=small`, `LLM_TIMEOUT_SECONDS=20`, `PUBLIC_BASE_URL=https://<design-agent fqdn>` |
| `partners` | `PUBLIC_BASE_URL=https://<partners fqdn>` |
| `yard-tools` | identity-based host settings (§3.6), `DATA_BACKEND=azure`, `COSMOS_ENDPOINT`, `COSMOS_DATABASE=shipyard` |
| `commit-api` | identity-based host settings (§3.6), `AUTH_MODE=entra`, `DATA_BACKEND=azure`, `API_AUDIENCE=<api URI>,<api client ID>`, `COSMOS_ENDPOINT`, `COSMOS_DATABASE=shipyard`, `SQL_SERVER=<server>.database.windows.net`, `SQL_DATABASE=shipyard-ledger`, `ORCHESTRATOR_CLIENT_ID` |
| `data-seed` (tower job) | `SEED_TARGET=tower`, `COSMOS_ENDPOINT`, `COSMOS_DATABASE=shipyard`, `SQL_SERVER=<server>.database.windows.net`, `SQL_DATABASE=shipyard-ledger`, `COMMIT_API_IDENTITY_NAME`, `COMMIT_API_CLIENT_ID` |
| `caj-seed-enclave` (enclave job) | `SEED_TARGET=enclave`, `ENCLAVE_BLOB_ENDPOINT`; the postdeploy hook adds the enclave documents per execution (§3.11) |

- `COMMIT_API_URL` = `https://<func-commit defaultHostName>`.
- Function apps do not set `SHIPYARD_DATA_DIR`. `function_app.py` sets its default to the vendored `data` folder next to it before settings are read (§10.1).
- Container images set `SHIPYARD_DATA_DIR=/app/data` in their Dockerfile.

## 8. APIM policies

Both templates are XML files loaded with `loadTextContent()`. Bicep substitutes tokens of the form `__NAME__` with `replace()`. `{{…}}` is not used, because it denotes APIM named values. The allowlist lists come from `loadJsonContent('../../../src/shared/shipyard_common/data/wp_allowlist.json')`, joined into comma-separated strings.

| Token | Value |
|---|---|
| `__ALLOWED_TOP__` | `jsonRpcFields` (`jsonrpc`, `id`, `method`, `params`) |
| `__ALLOWED_METHODS__` | `jsonRpcMethods` |
| `__ALLOWED_PARAMS__` | `paramsFields` |
| `__ALLOWED_MESSAGE__` | `messageFields` |
| `__ALLOWED_PART__` | `partFields` |
| `__ALLOWED_WP__` | `workPackageRequestFields` |
| `__ALLOWED_WINDOW__` | `windowFields` |
| `__ALLOWED_QUANTITIES__` | `quantityKeys` |
| `__MAX_BODY_BYTES__` | `maxBodyBytes` (16384) |
| `__BACKEND_RESOURCE__` | identifier URI of `shipyard-partners` |
| `__APIM_CLIENT_ID__` | client ID of `id-apim` |
| `__GATEWAY_BASE__` | `<apim gatewayUrl>/partners/<persona>/` |

**`partner-inbound.xml`** (operation `send-message`):

```xml
<policies>
  <inbound>
    <base />
    <!-- 1. Allowlist: a C# expression returns "" when the body is allowed, else the first violating JSON path -->
    <set-variable name="allowlistViolation" value="@{ /* fixed-depth walk, see rules below */ }" />
    <choose>
      <when condition="@((string)context.Variables["allowlistViolation"] != "")">
        <return-response>
          <set-status code="400" reason="Bad Request" />
          <set-header name="Content-Type" exists-action="override"><value>application/json</value></set-header>
          <set-body>@(new JObject(new JProperty("error", "ALLOWLIST_VIOLATION"),
                     new JProperty("message", (string)context.Variables["allowlistViolation"]),
                     new JProperty("details", new JArray((string)context.Variables["allowlistViolation"]))).ToString())</set-body>
        </return-response>
      </when>
    </choose>
    <!-- 2. Rate limit per subscription -->
    <rate-limit calls="30" renewal-period="60" />
    <!-- 3. Backend authentication with id-apim -->
    <authentication-managed-identity resource="__BACKEND_RESOURCE__" client-id="__APIM_CLIENT_ID__" />
    <!-- 4. Never forward the partner key -->
    <set-header name="Ocp-Apim-Subscription-Key" exists-action="delete" />
  </inbound>
  <backend><base /></backend>
  <outbound>
    <base />
    <choose>
      <when condition="@(context.Response.Body.As<string>(preserveContent: true).Length > 65536)">
        <return-response>
          <set-status code="502" reason="Bad Gateway" />
          <set-header name="Content-Type" exists-action="override"><value>application/json</value></set-header>
          <set-body>{"error":"UPSTREAM_ERROR","message":"partner response too large"}</set-body>
        </return-response>
      </when>
    </choose>
  </outbound>
  <on-error><base /></on-error>
</policies>
```

Allowlist expression rules. They mirror `allowlist.violations()` exactly; VAL-U03 runs the same cases through both implementations, and VAL-C02 runs them against the deployed gateway.

1. The raw body (`context.Request.Body.As<string>(preserveContent: true)`) is longer than `__MAX_BODY_BYTES__` → `$` (body too large).
2. The body is not a JSON object → `$`.
3. Top-level keys must be in `__ALLOWED_TOP__` (`jsonrpc`, `id`, `method`, `params`; violations such as `$.contactEmail` come first, in sorted order), and `method` must be in `__ALLOWED_METHODS__`.
4. Keys of `params` must be in `__ALLOWED_PARAMS__`. Keys of `params.message` must be in `__ALLOWED_MESSAGE__`. Each element of `params.message.parts` may only have keys in `__ALLOWED_PART__`.
5. Each `parts[i].data` may only have keys in `__ALLOWED_WP__`. `data.window` may only have keys in `__ALLOWED_WINDOW__`. `data.quantities` may only have keys in `__ALLOWED_QUANTITIES__`.
6. The first violation is returned as a JSON path such as `$.params.message.parts[0].data.contactEmail`.

The depth is fixed, so the expression needs no recursion. Split the token lists with `"__ALLOWED_WP__".Split(',')`. The expression must compile in the APIM policy expression subset (only `Newtonsoft.Json.Linq` and `System.Linq` types).

**`partner-agent-card.xml`** (operation `get-agent-card`):

- Inbound: `<base />`, `authentication-managed-identity` (same values as above), and delete the key header.
- Outbound: `<base />`, then `set-body` with an expression that parses the card as a `JObject` and sets every `supportedInterfaces[i].url` to `__GATEWAY_BASE__`. A2A clients therefore send JSON-RPC only to the gateway (06 §8.4).

## 9. Outputs (azd environment)

`main.bicep` outputs the following values. azd stores them in `.azure/<env>/.env` and passes them to hooks and scripts. No output contains a key or secret (`outputs-should-not-contain-secrets`).

| Output | Value |
|---|---|
| `AZURE_LOCATION`, `AZURE_TENANT_ID` | location, `tenant().tenantId` |
| `AZURE_RESOURCE_GROUP` | `rg-<env>-tower`: the default resource group for azd services |
| `AZURE_TOWER_RESOURCE_GROUP`, `AZURE_ENCLAVE_RESOURCE_GROUP`, `AZURE_PARTNERS_RESOURCE_GROUP` | the three RG names (used in `azure.yaml`) |
| `AZURE_CONTAINER_REGISTRY_ENDPOINT`, `AZURE_CONTAINER_REGISTRY_NAME` | ACR login server and name (azd pushes images here) |
| `UI_URL` | `https://<ui fqdn>` |
| `COMMIT_API_URL`, `YARD_TOOLS_MCP_URL`, `PARTNER_GATEWAY_URL`, `DESIGN_AGENT_URL` | §7 |
| `COSMOS_ENDPOINT`, `COSMOS_DATABASE` | account endpoint, `shipyard` |
| `SEARCH_ENDPOINT`, `SEARCH_INDEX` | `https://srch-<token>.search.windows.net`, `shipyard-knowledge` |
| `SQL_SERVER`, `SQL_SERVER_NAME`, `SQL_DATABASE` | FQDN, resource name, `shipyard-ledger` |
| `ENCLAVE_BLOB_ENDPOINT`, `ENCLAVE_STORAGE_NAME` | enclave blob endpoint, account name |
| `KEY_VAULT_URI` | vault URI |
| `SEED_TOWER_JOB_NAME`, `SEED_ENCLAVE_JOB_NAME` | names of the data seeding jobs (§3.11), used by `postdeploy.py` |
| `AZURE_OPENAI_ENDPOINT`, `CONTENT_SAFETY_ENDPOINT`, `FOUNDRY_PROJECT_ENDPOINT` | tower Foundry endpoints (§3.4) |
| `APPLICATIONINSIGHTS_CONNECTION_STRING`, `LOG_ANALYTICS_WORKSPACE_ID` | connection string, workspace `customerId` (KQL in 10) |
| `UI_CLIENT_ID`, `UI_APP_ID_URI`, `API_CLIENT_ID`, `API_APP_ID_URI`, `ENCLAVE_APP_ID_URI`, `TOOLS_APP_ID_URI`, `PARTNERS_APP_ID_URI` | Entra applications (§5) |
| `ENTRA_APP_UNIQUE_NAMES` | comma-separated `uniqueName`s (empty in `existing` mode), used by `postdown.py` |
| `ORCHESTRATOR_CLIENT_ID`, `COMMIT_API_CLIENT_ID`, `COMMIT_API_IDENTITY_NAME` | client IDs of `id-orchestrator` and `id-commit-api` and the name of `id-commit-api` (its SQL user; the tower seeding job receives the same values as settings, §3.11) |
| `ID_UI_PRINCIPAL_ID`, `ORCHESTRATOR_PRINCIPAL_ID`, `RISK_PRINCIPAL_ID`, `SAFETY_PRINCIPAL_ID`, `NEGOTIATION_PRINCIPAL_ID`, `APIM_PRINCIPAL_ID` | object IDs (checklist of §6, VAL-C02) |
| `ENTRA_MODE`, `LLM_MODE` | parameter values |

## 10. `azure.yaml` and hooks

### 10.1 Services

```yaml
name: smart-shipyard-case11
metadata:
  template: smart-shipyard-case11@1.0.0
requiredVersions:
  azd: ">= 1.25.0"
infra:
  provider: bicep
  path: infra
  module: main
services:
  ui:
    project: ./src/ui
    language: python
    host: containerapp
    docker: { path: ./Dockerfile, context: ../.., remoteBuild: true }
  orchestrator:
    project: ./src/orchestrator
    language: python
    host: containerapp
    docker: { path: ./Dockerfile, context: ../.., remoteBuild: true }
  solver:
    project: ./src/solver
    language: python
    host: containerapp
    docker: { path: ./Dockerfile, context: ../.., remoteBuild: true }
  design-agent:
    project: ./src/design_change_agent
    language: python
    host: containerapp
    resourceGroup: ${AZURE_ENCLAVE_RESOURCE_GROUP}
    docker: { path: ./Dockerfile, context: ../.., remoteBuild: true }
  partners:
    project: ./src/partners
    language: python
    host: containerapp
    resourceGroup: ${AZURE_PARTNERS_RESOURCE_GROUP}
    docker: { path: ./Dockerfile, context: ../.., remoteBuild: true }
  data-seed:
    project: ./src/data_seed
    language: python
    host: containerapp
    docker: { path: ./Dockerfile, context: ../.., remoteBuild: true }
    hooks:
      postdeploy:
        run: ../../infra/hooks/postdeploy.py
  yard-tools:
    project: ./src/yard_tools
    language: python
    host: function
    remoteBuild: true
    hooks:
      prepackage:
        posix: { shell: sh, run: python3 ../../scripts/vendor_shared.py }
        windows: { shell: pwsh, run: python ../../scripts/vendor_shared.py }
  commit-api:
    project: ./src/commit_api
    language: python
    host: function
    remoteBuild: true
    hooks:
      prepackage:
        posix: { shell: sh, run: python3 ../../scripts/vendor_shared.py --with-seed }
        windows: { shell: pwsh, run: python ../../scripts/vendor_shared.py --with-seed }
hooks:
  preprovision:
    run: infra/hooks/preprovision.py
  postprovision:
    run: infra/hooks/postprovision.py
  postdown:
    run: infra/hooks/postdown.py
```

Verified azd behaviour (azd 1.37.1):

- **Docker builds.** `docker.context: ../..` builds from the repository root, so Dockerfiles can `COPY src/shared` and `data`. A root `.dockerignore` excludes `.git`, `.azure`, `.local`, virtual environments, caches and tests.
- **`remoteBuild: true`** builds in ACR Tasks. azd ≥ 1.23.9 falls back to a local Docker build automatically when ACR Tasks are not allowed, and azd ≥ 1.25.0 fixes parallel remote builds.
- **Python hooks.** A hook whose `run` is a `.py` file runs with azd's Python executor (azd ≥ 1.23.15):
  - its working directory is the script's directory;
  - when a `requirements.txt` sits next to the script, azd creates a virtual environment (`infra/hooks/hooks_env/`, git-ignored) and installs it;
  - all azd environment values are passed as environment variables.
- **Container Apps jobs.** `host: containerapp` also deploys to a `Microsoft.App/jobs` resource tagged with `azd-service-name` (azd ≥ 1.23.8): azd builds and pushes the image, updates the job's image and sets `SERVICE_<NAME>_RESOURCE_EXISTS` for it. A job has no endpoint.
- **Service hooks.** The `run` path of a service hook is relative to the service project; azd only accepts scripts inside the project root. `../../infra/hooks/postdeploy.py` therefore runs like the global hooks (working directory `infra/hooks`, virtual environment `infra/hooks/hooks_env`). `azd up` and `azd deploy` run it after the `data-seed` image is deployed.
- **Inline service hooks.** These run with the service's project directory as the working directory. `vendor_shared.py` therefore copies into the current directory:
  - `src/shared/shipyard_common` → `./shipyard_common`;
  - with `--with-seed`, also `data/seed` → `./data/seed`.

  The vendored folders are git-ignored. Services may deploy in parallel, and each hook writes only into its own project.
- **Function packages.** Function apps use remote build (Oryx), which installs `requirements.txt`. Each function project's `requirements.txt` therefore includes the dependencies of `shipyard_common` that the function uses. `.funcignore` excludes `__pycache__`, `.venv`, `tests` and `local.settings.json`.

### 10.2 Hooks

All hooks are Python 3.12 and use only Python packages (`infra/hooks/requirements.txt`: `azure-identity`, `azure-search-documents`, `httpx`, pinned). No Azure CLI (DEP-03). The hooks never connect to Cosmos DB, SQL or the enclave storage: their perimeters admit only managed identities of the subscription and private endpoint traffic (§3.10), so the data seeding jobs seed them (§3.11).

- **Credential.** Hooks use `AzureDeveloperCliCredential(tenant_id=AZURE_TENANT_ID)`, i.e. the `azd auth login` identity.
- **ARM calls.** They use `httpx` against `https://management.azure.com` with a token for `https://management.azure.com/.default`.
- **Shared code.** No hook imports `shipyard_common`. `postdeploy.py` imports the standard-library module `shipyard_seed.documents` by adding `<repo>/src/data_seed` to `sys.path` (`hooklib.use_seed_code()`).
- **Output.** Every step logs one line `[hook] <step>: <result>`.
- **Errors.** A failure exits non-zero with an actionable message.

**`preprovision.py`** (validation only; changes nothing except resource provider registration):

1. Python ≥ 3.12 and `AZURE_LOCATION`, `AZURE_SUBSCRIPTION_ID` and `AZURE_PRINCIPAL_ID` are set.
2. Register the resource providers if they are not registered (`POST …/providers/<ns>/register`, then poll until registered):
   - `Microsoft.App`, `Microsoft.ApiManagement`, `Microsoft.CognitiveServices`, `Microsoft.ContainerRegistry`, `Microsoft.DocumentDB`;
   - `Microsoft.Insights`, `Microsoft.KeyVault`, `Microsoft.ManagedIdentity`, `Microsoft.Network`, `Microsoft.OperationalInsights`;
   - `Microsoft.Search`, `Microsoft.Sql`, `Microsoft.Storage`, `Microsoft.Web`.
3. Model availability (NFR-08):
   - Call `GET …/providers/Microsoft.CognitiveServices/locations/{location}/models?api-version=2024-10-01` and require each configured model name + version with the configured SKU.
   - Call `GET …/locations/{location}/usages?api-version=2024-10-01` and warn when `limit − currentValue` of `OpenAI.<SKU>.<model>` is below the requested capacity. For `small`, the tower and enclave capacities are summed.
   - A missing model fails with the list of available `gpt-*` models and versions in the region and how to set `SMALL_MODEL_*` / `REASONING_MODEL_*`.
4. `ENTRA_MODE=existing` → all ten `EXISTING_*` values are set.
5. Warn when soft-deleted Key Vaults, Cognitive Services accounts or API Management services tagged with this `azd-env-name` exist in the region (from earlier `azd down` without `--purge`).

**`postprovision.py`** (idempotent, DATA-01). Step 1 retries on HTTP 403 with exponential backoff for up to **10 minutes**, because data-plane role assignments propagate slowly.

1. **AI Search:** `SearchIndexClient.create_or_update_index` with the index of [05 §4](05-data-model-and-mock-data.md#4-knowledge-index-azure-ai-search) (semantic configuration `default`), then `SearchClient.merge_or_upload_documents` with `data/knowledge/knowledge-documents.json`. AI Search keeps its public endpoint (Entra only).
2. **`ENTRA_MODE=existing`:** print the checklist of §6.
3. **Summary:** print `UI_URL`, the next steps (`azd deploy` if not run by `azd up`; seeding by the `data-seed` postdeploy hook; warm-up in the presenter panel) and the roles of the deployer.

**`postdeploy.py`** (service hook of `data-seed`, idempotent, DATA-01, SEC-10). It seeds Cosmos DB, the SQL ledger and the enclave storage through the data seeding jobs (§3.11). ARM calls use `api-version=2025-01-01`.

1. **Image:** `GET` the tower job and read the image of its container `main`. The placeholder image means that the service is not deployed yet: fail with "deploy the seed image first with `azd deploy data-seed`".
2. **Tower job:** `POST …/jobs/caj-seed-tower-<token>/start` without a body. The start is an asynchronous operation: on `202`, poll the `Location` header until it returns the execution `name`.
3. **Enclave job:** `GET` the enclave job, then `POST …/jobs/caj-seed-enclave-<token>/start` with an execution template: the job's container `main` (name, resources, environment) with the tower job's image and `SEED_ENCLAVE_DOCUMENTS` added. The documents come from `data/enclave` with the blob layout of [05 §5](05-data-model-and-mock-data.md#5-enclave-documents): `work-type-map.json` goes to `reference/`, every other file to the container named by its first path segment.
4. **Wait:** poll `GET …/executions/<name>` every 15 s until both executions reach a terminal status (`Succeeded`, `Failed`, `Stopped`, `Degraded`), for at most 30 minutes.
5. **Result:** a failed start or an execution that did not succeed is logged with the job's portal location (*Execution history* has the console logs) and makes the hook exit 1, which stops `azd up`. Re-run with `azd hooks run postdeploy --service data-seed`.

**`postdown.py`:**

- Only when `ENTRA_MODE=create` and `ENTRA_APP_UNIQUE_NAMES` is set. For each name:
  - `GET https://graph.microsoft.com/v1.0/applications(uniqueName='<name>')?$select=id`;
  - `DELETE /applications/{id}`;
  - then `DELETE /directory/deletedItems/{id}` (permanent delete, so the `uniqueName` can be reused).
- Missing applications are skipped. A Graph failure prints the manual cleanup steps and exits with 0, so teardown of Azure resources is never blocked.

`azd down --purge --force` deletes the three resource groups (all tagged with `azd-env-name`) with the network, private endpoints, private DNS zones, network security perimeters and jobs, and purges Key Vault, Foundry resources and API Management. `postdown.py` then removes the Entra applications (DEP-05, VAL-C07).

## 11. Footprint and cost

Lowest SKUs that satisfy the demo (NFR-05). Approximate list prices, for orientation only:

| Resource | SKU | Cost driver |
|---|---|---|
| API Management | Basic v2, 1 unit | Largest fixed cost (~USD 150/month) |
| AI Search | Basic | ~USD 75/month |
| Container Apps | Consumption, 5 apps × 1 replica always on; 2 seeding jobs | vCPU-seconds while running (a seeding execution takes a few minutes) |
| Functions | Flex Consumption, 2 apps × 1 always-ready instance (2 GB) | always-ready baseline + executions |
| Azure SQL | Basic (5 DTU) | ~USD 5/month |
| Cosmos DB | Serverless | Request units consumed |
| Foundry models | GlobalStandard | Tokens; one replan ≈ 5 narration calls + 1 briefing + 1 summary + 1 enclave summary |
| ACR / Key Vault / Log Analytics / App Insights / Storage | Basic / Standard / PerGB2018 | Small |
| Private endpoints / private DNS zones | 5 endpoints, 5 zones (§3.10) | ~USD 7/month per endpoint plus processed data; ~USD 0.50/month per zone. The virtual network and the network security perimeters have no charge |

Tear down after the demo with `azd down --purge --force` ([11 §6](11-deployment.md#6-teardown)).

## 12. Verified facts and open risks

Verified in this repository's toolchain:

- Bicep type availability of every resource type and API version in §3.
- The Graph Bicep syntax of §5: applications, service principals, `appRoleAssignedTo`, nested `federatedIdentityCredentials` and `oauth2PermissionGrants`.
- `deployer()` (`objectId`, `userPrincipalName`, `tenantId`).
- The azd `azure.yaml` schema fields of §10.1, the Python hook executor and the hook working directories (azd 1.37.1).
- The resource names that `bicep snapshot` predicts pass azd's reserved-name preflight check (§2.2); private DNS zones are exempt from it (azd ≥ 1.24.2).
- azd deploys `Microsoft.App/jobs` with `host: containerapp` (azd ≥ 1.23.8) and resolves service hooks inside the project root (§10.1).
- `mssql-python` 1.16 `token_provider=` with an `azure-identity` credential.

Verified in a subscription whose Azure Policy forces private access on the data services and tags public IPs (§3.10):

- A Container Apps environment in a virtual network fails with `SubscriptionNotRegisteredForFeature` (`Microsoft.Network/AllowBringYourOwnPublicIpAddress`). Without a network it needs no public IP.
- The policy leaves `publicNetworkAccess: SecuredByPerimeter` unchanged. A Container Apps job without a network, with a user-assigned managed identity, reads and writes Cosmos DB, Storage and Key Vault and logs in to SQL through an enforced perimeter with the subscription rule. A user token from outside gets HTTP 403.
- A Flex Consumption app with virtual network integration reaches the associated Cosmos DB and SQL through their private endpoints (SQL sees the app's private address) and deploys with remote build to its private host storage.
- With enforced associations, ARM still creates Cosmos DB containers, SQL databases, blob containers and Key Vault secrets.
- Two Flex Consumption apps share one `/26` subnet when they join it one after the other; joined in parallel, one of them fails with `Failed to acquire ServiceAssociationLinkLease`. Re-deploying the network (inline subnets) and both apps keeps the service association link.
- The SQL Microsoft Entra administrator of a managed identity uses its client ID as `sid` with `principalType: 'Application'`.

Not verifiable without a subscription. Each is covered by a cloud validation in [12-validation.md](12-validation.md) and a fallback:

| Risk | Validation | Fallback |
|---|---|---|
| `gpt-6.1-sol` / `gpt-6-luna` models or quota not available in the region | preprovision check, VAL-C01 | Set `SMALL_MODEL_*` / `REASONING_MODEL_*` to an available GPT model, or `LLM_MODE=offline` (templates) |
| The APIM allowlist expression does not compile, or differs from `allowlist.violations()` | VAL-C02 allowlist cases | Fix the expression; the partner app's own allowlist check (06 §8.3) still protects the boundary |
| OBO consent error `AADSTS65001` | VAL-C03 | `GRANT_ADMIN_CONSENT=true` (§5.4) |
| Tenant policy blocks custom identifier URIs or app creation | VAL-C01 | `entraMode=existing` (§6) |
| MCP triggers not covered by the always-ready `http` group | VAL-C04 first-run latency | Warm-up (06 §3) |
| Placeholder image port ≠ target port during the first provision | VAL-C01 | None needed: the first `azd deploy` replaces the image |
| A seeding execution fails (for example a role assignment that takes longer than 10 minutes to propagate) | postdeploy hook result, VAL-C01 | `azd hooks run postdeploy --service data-seed` (idempotent); the job's *Execution history* shows the console logs |
| Network security perimeter support for Cosmos DB and Azure SQL Database is in public preview and may change | VAL-C01 (seeding jobs), VAL-C02 | The function apps use private endpoints and are unaffected; re-run the seeding with `azd hooks run postdeploy --service data-seed`; alternatives in [ADR-16](04-architecture-decisions.md#adr-16) |
