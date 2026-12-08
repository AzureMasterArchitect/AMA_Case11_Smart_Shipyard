// Smart Shipyard (Case 11): subscription-level entry point of the azd template (08-infrastructure.md).
// Creates the three resource groups (tower, enclave, partners) and composes the modules.
targetScope = 'subscription'

// ---------------------------------------------------------------------------------------------
// Parameters (08 §2.1); main.parameters.json binds them to azd environment variables.
// ---------------------------------------------------------------------------------------------

@minLength(1)
@maxLength(20)
@description('azd environment name: resource-group names, tags and the resource token.')
param environmentName string

@minLength(1)
@description('Region of every resource (suggested: japaneast).')
param location string

@description('Object ID of the deployer (data-plane roles, SQL administrator, app roles).')
param principalId string

@description('Principal type of the deployer. App roles for people (G04) are skipped for a service principal.')
@allowed(['User', 'ServicePrincipal'])
param principalType string = 'User'

@description('LLM_MODE of the orchestrator and the design agent.')
@allowed(['online', 'offline'])
param llmMode string = 'online'

@description('create: Bicep creates the Entra applications; existing: they are prepared by an administrator (08 §6).')
@allowed(['create', 'existing'])
param entraMode string = 'create'

@description('entraMode=existing: client ID of shipyard-api.')
param existingApiClientId string = ''

@description('entraMode=existing: client ID of shipyard-ui.')
param existingUiClientId string = ''

@description('entraMode=existing: client ID of shipyard-enclave.')
param existingEnclaveClientId string = ''

@description('entraMode=existing: client ID of shipyard-tools.')
param existingToolsClientId string = ''

@description('entraMode=existing: client ID of shipyard-partners.')
param existingPartnersClientId string = ''

@description('entraMode=existing: identifier URI of shipyard-api.')
param existingApiAppIdUri string = ''

@description('entraMode=existing: identifier URI of shipyard-ui.')
param existingUiAppIdUri string = ''

@description('entraMode=existing: identifier URI of shipyard-enclave.')
param existingEnclaveAppIdUri string = ''

@description('entraMode=existing: identifier URI of shipyard-tools.')
param existingToolsAppIdUri string = ''

@description('entraMode=existing: identifier URI of shipyard-partners.')
param existingPartnersAppIdUri string = ''

@description('Create tenant-wide delegated permission grants (needs an administrator, 08 §5.4).')
param grantAdminConsent bool = false

@description('Model of the tower `reasoning` deployment.')
param reasoningModelName string = 'gpt-6.1-sol'

@description('Model version of the tower `reasoning` deployment.')
param reasoningModelVersion string = '2026-09-29'

@description('Capacity of the tower `reasoning` deployment (K TPM).')
param reasoningModelCapacity int = 10

@description('Model of the tower and enclave `small` deployments.')
param smallModelName string = 'gpt-6-luna'

@description('Model version of the tower and enclave `small` deployments.')
param smallModelVersion string = '2026-09-22'

@description('Capacity of the tower `small` deployment (K TPM).')
param smallModelCapacity int = 30

@description('Capacity of the enclave `small` deployment (K TPM).')
param enclaveModelCapacity int = 10

@description('Deployment SKU of all model deployments.')
param modelSkuName string = 'GlobalStandard'

@description('Publisher e-mail address of API Management.')
param apimPublisherEmail string = 'noreply@example.com'

@description('True when ca-ui exists (azd image upsert).')
param uiExists bool = false

@description('True when ca-orchestrator exists (azd image upsert).')
param orchestratorExists bool = false

@description('True when ca-solver exists (azd image upsert).')
param solverExists bool = false

@description('True when ca-design-agent exists (azd image upsert).')
param designAgentExists bool = false

@description('True when ca-partners exists (azd image upsert).')
param partnersExists bool = false

@description('True when caj-seed-tower exists (azd image upsert).')
param dataSeedExists bool = false

// ---------------------------------------------------------------------------------------------
// Naming and tags (08 §2.2, §2.3)
// ---------------------------------------------------------------------------------------------

var resourceToken = toLower(uniqueString(subscription().id, environmentName, location))
var tags = {
  'azd-env-name': environmentName
  solution: 'smart-shipyard-case11'
}
var towerResourceGroupName = 'rg-${environmentName}-tower'
var enclaveResourceGroupName = 'rg-${environmentName}-enclave'
var partnersResourceGroupName = 'rg-${environmentName}-partners'
var createEntra = entraMode == 'create'

var uiAppName = 'ca-ui-${resourceToken}'
var orchestratorAppName = 'ca-orchestrator-${resourceToken}'
var solverAppName = 'ca-solver-${resourceToken}'

// Private DNS zones of the tower private endpoints (08 §3.10).
var privateDnsZoneNames = {
  blob: 'privatelink.blob.${environment().suffixes.storage}'
  cosmos: 'privatelink.documents.azure.com'
  queue: 'privatelink.queue.${environment().suffixes.storage}'
  sql: 'privatelink${environment().suffixes.sqlServerHostname}'
  table: 'privatelink.table.${environment().suffixes.storage}'
}

resource towerRg 'Microsoft.Resources/resourceGroups@2024-11-01' = {
  name: towerResourceGroupName
  location: location
  tags: tags
}

resource enclaveRg 'Microsoft.Resources/resourceGroups@2024-11-01' = {
  name: enclaveResourceGroupName
  location: location
  tags: tags
}

resource partnersRg 'Microsoft.Resources/resourceGroups@2024-11-01' = {
  name: partnersResourceGroupName
  location: location
  tags: tags
}

// ---------------------------------------------------------------------------------------------
// Tower: identities, monitoring, registry, Key Vault, data, models
// ---------------------------------------------------------------------------------------------

module identities 'modules/identity/identities.bicep' = {
  name: 'identities'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
  }
}

var ids = identities.outputs.identities

// Tower network (08 §3.10, SEC-10): the function apps reach their host storage, Cosmos DB and SQL through private
// endpoints. The Container Apps environments stay outside any network (a network would add a public IP).
module towerNetwork 'modules/shared/virtual-network.bicep' = {
  name: 'tower-network'
  scope: towerRg
  params: {
    location: location
    tags: tags
    name: 'vnet-tower-${resourceToken}'
    addressPrefix: '10.10.0.0/16'
    subnets: [
      { name: 'snet-functions', addressPrefix: '10.10.0.0/26', delegation: 'Microsoft.App/environments' }
      { name: 'snet-private-endpoints', addressPrefix: '10.10.1.0/26' }
    ]
    privateDnsZoneNames: map(items(privateDnsZoneNames), zone => zone.value)
  }
}

var subnetIds = towerNetwork.outputs.subnetIds
var privateDnsZoneIds = towerNetwork.outputs.privateDnsZoneIds

module monitoring 'modules/tower/monitoring.bicep' = {
  name: 'monitoring'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
  }
}

module registry 'modules/tower/registry.bicep' = {
  name: 'registry'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    pullPrincipalIds: [
      ids.ui.principalId
      ids.orchestrator.principalId
      ids.solver.principalId
      ids['seed-tower'].principalId
    ]
    principalId: principalId
    principalType: principalType
  }
}

module keyVault 'modules/tower/keyvault.bicep' = {
  name: 'keyvault'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    negotiationPrincipalId: ids['agent-negotiation'].principalId
  }
}

module cosmos 'modules/tower/cosmos.bicep' = {
  name: 'cosmos'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    orchestratorPrincipalId: ids.orchestrator.principalId
    commitApiPrincipalId: ids['commit-api'].principalId
    yardToolsPrincipalId: ids['yard-tools'].principalId
    seedPrincipalId: ids['seed-tower'].principalId
    privateEndpointSubnetId: subnetIds['snet-private-endpoints']
    privateDnsZoneId: privateDnsZoneIds[privateDnsZoneNames.cosmos]
  }
}

module sql 'modules/tower/sql.bicep' = {
  name: 'sql'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    administrator: ids['seed-tower']
    privateEndpointSubnetId: subnetIds['snet-private-endpoints']
    privateDnsZoneId: privateDnsZoneIds[privateDnsZoneNames.sql]
  }
}

module search 'modules/tower/search.bicep' = {
  name: 'search'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    riskPrincipalId: ids['agent-risk'].principalId
    principalId: principalId
    principalType: principalType
  }
}

module foundry 'modules/tower/foundry.bicep' = {
  name: 'foundry'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    deployments: [
      {
        name: 'reasoning'
        model: reasoningModelName
        version: reasoningModelVersion
        capacity: reasoningModelCapacity
      }
      {
        name: 'small'
        model: smallModelName
        version: smallModelVersion
        capacity: smallModelCapacity
      }
    ]
    modelSkuName: modelSkuName
    searchServiceName: search.outputs.name
    riskPrincipalId: ids['agent-risk'].principalId
    orchestratorPrincipalId: ids.orchestrator.principalId
    negotiationPrincipalId: ids['agent-negotiation'].principalId
    principalId: principalId
    principalType: principalType
  }
}

module towerEnv 'modules/shared/container-env.bicep' = {
  name: 'tower-environment'
  scope: towerRg
  params: {
    location: location
    tags: tags
    name: 'cae-tower-${resourceToken}'
    logAnalyticsWorkspaceName: monitoring.outputs.workspaceName
    logAnalyticsResourceGroupName: towerRg.name
  }
}

// SEC-10: the orchestrator and the tower seeding job reach Cosmos DB, SQL and Key Vault through this perimeter.
module towerPerimeter 'modules/shared/network-perimeter.bicep' = {
  name: 'tower-perimeter'
  scope: towerRg
  params: {
    location: location
    tags: tags
    name: 'nsp-tower-${resourceToken}'
    members: {
      cosmos: cosmos.outputs.id
      sql: sql.outputs.id
      vault: keyVault.outputs.id
    }
  }
}

var uiUrl = 'https://${uiAppName}.${towerEnv.outputs.defaultDomain}'
var orchestratorInternalUrl = 'https://${orchestratorAppName}.internal.${towerEnv.outputs.defaultDomain}'
var solverInternalUrl = 'https://${solverAppName}.internal.${towerEnv.outputs.defaultDomain}'

// ---------------------------------------------------------------------------------------------
// Microsoft Entra applications (08 §5, §6)
// ---------------------------------------------------------------------------------------------

module entra 'modules/identity/entra-apps.bicep' = if (createEntra) {
  name: 'entra-apps'
  scope: towerRg
  params: {
    environmentName: environmentName
    resourceToken: resourceToken
    uiUrl: uiUrl
    uiIdentityPrincipalId: ids.ui.principalId
    orchestratorPrincipalId: ids.orchestrator.principalId
    toolAgentPrincipalIds: [
      ids['agent-risk'].principalId
      ids['agent-safety'].principalId
      ids['agent-negotiation'].principalId
    ]
    apimPrincipalId: ids.apim.principalId
    principalId: principalId
    principalType: principalType
    grantAdminConsent: grantAdminConsent
  }
}

var uiClientId = createEntra ? entra!.outputs.uiClientId : existingUiClientId
var uiAppIdUri = createEntra ? entra!.outputs.uiAppIdUri : existingUiAppIdUri
var apiClientId = createEntra ? entra!.outputs.apiClientId : existingApiClientId
var apiAppIdUri = createEntra ? entra!.outputs.apiAppIdUri : existingApiAppIdUri
var enclaveClientId = createEntra ? entra!.outputs.enclaveClientId : existingEnclaveClientId
var enclaveAppIdUri = createEntra ? entra!.outputs.enclaveAppIdUri : existingEnclaveAppIdUri
var toolsClientId = createEntra ? entra!.outputs.toolsClientId : existingToolsClientId
var toolsAppIdUri = createEntra ? entra!.outputs.toolsAppIdUri : existingToolsAppIdUri
var partnersClientId = createEntra ? entra!.outputs.partnersClientId : existingPartnersClientId
var partnersAppIdUri = createEntra ? entra!.outputs.partnersAppIdUri : existingPartnersAppIdUri

// ---------------------------------------------------------------------------------------------
// Enclave and partner resource groups
// ---------------------------------------------------------------------------------------------

module enclave 'modules/enclave/enclave.bicep' = {
  name: 'enclave'
  scope: enclaveRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    towerResourceGroupName: towerRg.name
    logAnalyticsWorkspaceName: monitoring.outputs.workspaceName
    registryName: registry.outputs.name
    registryServer: registry.outputs.loginServer
    designAgentExists: designAgentExists
    llmMode: llmMode
    enclaveAppIdUri: enclaveAppIdUri
    enclaveClientId: enclaveClientId
    orchestratorClientId: ids.orchestrator.clientId
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
    smallModelName: smallModelName
    smallModelVersion: smallModelVersion
    enclaveModelCapacity: enclaveModelCapacity
    modelSkuName: modelSkuName
  }
}

module partners 'modules/partners/partners.bicep' = {
  name: 'partners'
  scope: partnersRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    towerResourceGroupName: towerRg.name
    logAnalyticsWorkspaceName: monitoring.outputs.workspaceName
    registryName: registry.outputs.name
    registryServer: registry.outputs.loginServer
    partnersExists: partnersExists
    partnersClientId: partnersClientId
    partnersAppIdUri: partnersAppIdUri
    apimClientId: ids.apim.clientId
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
  }
}

// ---------------------------------------------------------------------------------------------
// Tower: API Management and function apps
// ---------------------------------------------------------------------------------------------

module apim 'modules/tower/apim.bicep' = {
  name: 'apim'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    publisherEmail: apimPublisherEmail
    apimIdentity: ids.apim
    appInsightsName: monitoring.outputs.appInsightsName
    keyVaultName: keyVault.outputs.name
    partnersFqdn: partners.outputs.fqdn
    partnersAppIdUri: partnersAppIdUri
  }
}

module functionStorage 'modules/tower/function-storage.bicep' = {
  name: 'function-storage'
  scope: towerRg
  params: {
    location: location
    resourceToken: resourceToken
    tags: tags
    functionPrincipalIds: [
      ids['yard-tools'].principalId
      ids['commit-api'].principalId
    ]
    privateEndpointSubnetId: subnetIds['snet-private-endpoints']
    privateDnsZoneIds: {
      blob: privateDnsZoneIds[privateDnsZoneNames.blob]
      queue: privateDnsZoneIds[privateDnsZoneNames.queue]
      table: privateDnsZoneIds[privateDnsZoneNames.table]
    }
  }
}

module yardTools 'modules/tower/function-app.bicep' = {
  name: 'yard-tools'
  scope: towerRg
  params: {
    location: location
    tags: tags
    planName: 'plan-tools-${resourceToken}'
    appName: 'func-tools-${resourceToken}'
    serviceName: 'yard-tools'
    identity: ids['yard-tools']
    storageAccountName: functionStorage.outputs.name
    deploymentContainerName: 'deploy-yard-tools'
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
    virtualNetworkSubnetId: subnetIds['snet-functions']
    appSettings: {
      DATA_BACKEND: 'azure'
      COSMOS_ENDPOINT: cosmos.outputs.endpoint
      COSMOS_DATABASE: cosmos.outputs.databaseName
    }
    easyAuth: {
      clientId: toolsClientId
      audience: toolsAppIdUri
      allowedApplications: [
        ids.orchestrator.clientId
        ids['agent-risk'].clientId
        ids['agent-safety'].clientId
        ids['agent-negotiation'].clientId
      ]
      excludedPaths: [
        '/api/health'
      ]
    }
  }
}

module commitApi 'modules/tower/function-app.bicep' = {
  name: 'commit-api'
  scope: towerRg
  params: {
    location: location
    tags: tags
    planName: 'plan-commit-${resourceToken}'
    appName: 'func-commit-${resourceToken}'
    serviceName: 'commit-api'
    identity: ids['commit-api']
    storageAccountName: functionStorage.outputs.name
    deploymentContainerName: 'deploy-commit-api'
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
    virtualNetworkSubnetId: subnetIds['snet-functions']
    appSettings: {
      AUTH_MODE: 'entra'
      DATA_BACKEND: 'azure'
      API_AUDIENCE: '${apiAppIdUri},${apiClientId}'
      COSMOS_ENDPOINT: cosmos.outputs.endpoint
      COSMOS_DATABASE: cosmos.outputs.databaseName
      SQL_SERVER: sql.outputs.serverFqdn
      SQL_DATABASE: sql.outputs.databaseName
      ORCHESTRATOR_CLIENT_ID: ids.orchestrator.clientId
    }
  }
  // Both apps join snet-functions. A join holds the subnet's service association link lease, so concurrent joins
  // fail with "Failed to acquire ServiceAssociationLinkLease"; the apps are deployed one after the other (08 §3.10).
  dependsOn: [
    yardTools
  ]
}

var commitApiUrl = 'https://${commitApi.outputs.defaultHostName}'
var yardToolsMcpUrl = 'https://${yardTools.outputs.defaultHostName}/runtime/webhooks/mcp'

// ---------------------------------------------------------------------------------------------
// Tower: container apps (08 §3.5, §7)
// ---------------------------------------------------------------------------------------------

module ui 'modules/shared/container-app.bicep' = {
  name: 'ui-app'
  scope: towerRg
  params: {
    location: location
    tags: tags
    name: uiAppName
    serviceName: 'ui'
    environmentId: towerEnv.outputs.id
    exists: uiExists
    registryServer: registry.outputs.loginServer
    identities: [
      ids.ui
    ]
    externalIngress: true
    targetPort: 8000
    cpu: '0.5'
    memory: '1Gi'
    env: [
      { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.appInsightsConnectionString }
      { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
      { name: 'AZURE_CLIENT_ID', value: ids.ui.clientId }
      { name: 'AUTH_MODE', value: 'entra' }
      { name: 'DATA_BACKEND', value: 'azure' }
      { name: 'API_AUDIENCE', value: '${uiAppIdUri},${uiClientId}' }
      { name: 'UI_CLIENT_ID', value: uiClientId }
      { name: 'UI_APP_ID_URI', value: uiAppIdUri }
      { name: 'API_CLIENT_ID', value: apiClientId }
      { name: 'API_APP_ID_URI', value: apiAppIdUri }
      { name: 'ORCHESTRATOR_URL', value: orchestratorInternalUrl }
      { name: 'COMMIT_API_URL', value: commitApiUrl }
    ]
  }
}

module orchestrator 'modules/shared/container-app.bicep' = {
  name: 'orchestrator-app'
  scope: towerRg
  params: {
    location: location
    tags: tags
    name: orchestratorAppName
    serviceName: 'orchestrator'
    environmentId: towerEnv.outputs.id
    exists: orchestratorExists
    registryServer: registry.outputs.loginServer
    identities: [
      ids.orchestrator
      ids['agent-risk']
      ids['agent-negotiation']
      ids['agent-safety']
      ids['agent-schedule']
    ]
    externalIngress: false
    targetPort: 8088
    cpu: '1.0'
    memory: '2Gi'
    env: [
      { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.appInsightsConnectionString }
      { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
      { name: 'AZURE_CLIENT_ID', value: ids.orchestrator.clientId }
      { name: 'LLM_MODE', value: llmMode }
      { name: 'DATA_BACKEND', value: 'azure' }
      { name: 'ORCHESTRATOR_CLIENT_ID', value: ids.orchestrator.clientId }
      { name: 'RISK_CLIENT_ID', value: ids['agent-risk'].clientId }
      { name: 'NEGOTIATION_CLIENT_ID', value: ids['agent-negotiation'].clientId }
      { name: 'SAFETY_CLIENT_ID', value: ids['agent-safety'].clientId }
      { name: 'SCHEDULE_CLIENT_ID', value: ids['agent-schedule'].clientId }
      { name: 'COSMOS_ENDPOINT', value: cosmos.outputs.endpoint }
      { name: 'COSMOS_DATABASE', value: cosmos.outputs.databaseName }
      { name: 'SEARCH_ENDPOINT', value: search.outputs.endpoint }
      { name: 'SEARCH_INDEX', value: search.outputs.indexName }
      { name: 'AZURE_OPENAI_ENDPOINT', value: foundry.outputs.openAiEndpoint }
      { name: 'SMALL_MODEL_DEPLOYMENT', value: 'small' }
      { name: 'REASONING_MODEL_DEPLOYMENT', value: 'reasoning' }
      { name: 'LLM_TIMEOUT_SECONDS', value: '20' }
      { name: 'CONTENT_SAFETY_ENDPOINT', value: foundry.outputs.contentSafetyEndpoint }
      { name: 'FOUNDRY_PROJECT_ENDPOINT', value: foundry.outputs.projectEndpoint }
      { name: 'DESIGN_AGENT_URL', value: enclave.outputs.designAgentUrl }
      { name: 'DESIGN_AGENT_AUDIENCE', value: enclaveAppIdUri }
      { name: 'PARTNER_GATEWAY_URL', value: apim.outputs.partnerGatewayUrl }
      { name: 'KEY_VAULT_URI', value: keyVault.outputs.uri }
      { name: 'SOLVER_URL', value: solverInternalUrl }
      { name: 'YARD_TOOLS_MCP_URL', value: yardToolsMcpUrl }
      { name: 'YARD_TOOLS_AUDIENCE', value: toolsAppIdUri }
      { name: 'COMMIT_API_URL', value: commitApiUrl }
    ]
  }
}

module solver 'modules/shared/container-app.bicep' = {
  name: 'solver-app'
  scope: towerRg
  params: {
    location: location
    tags: tags
    name: solverAppName
    serviceName: 'solver'
    environmentId: towerEnv.outputs.id
    exists: solverExists
    registryServer: registry.outputs.loginServer
    identities: [
      ids.solver
    ]
    externalIngress: false
    targetPort: 8083
    cpu: '1.0'
    memory: '2Gi'
    env: [
      { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.appInsightsConnectionString }
      { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
      { name: 'AZURE_CLIENT_ID', value: ids.solver.clientId }
    ]
  }
}

// ---------------------------------------------------------------------------------------------
// Tower: data seeding job (08 §3.11). azd deploys the data-seed image to it; its postdeploy hook starts it and the
// enclave seeding job, which reach Cosmos DB, SQL and the enclave storage through their private endpoints.
// ---------------------------------------------------------------------------------------------

module dataSeed 'modules/shared/container-job.bicep' = {
  name: 'seed-tower-job'
  scope: towerRg
  params: {
    location: location
    tags: tags
    name: 'caj-seed-tower-${resourceToken}'
    serviceName: 'data-seed'
    environmentId: towerEnv.outputs.id
    exists: dataSeedExists
    registryServer: registry.outputs.loginServer
    identity: ids['seed-tower']
    env: [
      { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.appInsightsConnectionString }
      { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
      { name: 'AZURE_CLIENT_ID', value: ids['seed-tower'].clientId }
      { name: 'SEED_TARGET', value: 'tower' }
      { name: 'COSMOS_ENDPOINT', value: cosmos.outputs.endpoint }
      { name: 'COSMOS_DATABASE', value: cosmos.outputs.databaseName }
      { name: 'SQL_SERVER', value: sql.outputs.serverFqdn }
      { name: 'SQL_DATABASE', value: sql.outputs.databaseName }
      { name: 'COMMIT_API_IDENTITY_NAME', value: ids['commit-api'].name }
      { name: 'COMMIT_API_CLIENT_ID', value: ids['commit-api'].clientId }
    ]
  }
}

// ---------------------------------------------------------------------------------------------
// Outputs (08 §9): azd writes them to .azure/<env>/.env for services, hooks and scripts.
// ---------------------------------------------------------------------------------------------

output AZURE_LOCATION string = location
output AZURE_TENANT_ID string = tenant().tenantId
output AZURE_RESOURCE_GROUP string = towerRg.name
output AZURE_TOWER_RESOURCE_GROUP string = towerRg.name
output AZURE_ENCLAVE_RESOURCE_GROUP string = enclaveRg.name
output AZURE_PARTNERS_RESOURCE_GROUP string = partnersRg.name
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = registry.outputs.loginServer
output AZURE_CONTAINER_REGISTRY_NAME string = registry.outputs.name

output UI_URL string = 'https://${ui.outputs.fqdn}'
output COMMIT_API_URL string = commitApiUrl
output YARD_TOOLS_MCP_URL string = yardToolsMcpUrl
output PARTNER_GATEWAY_URL string = apim.outputs.partnerGatewayUrl
output DESIGN_AGENT_URL string = enclave.outputs.designAgentUrl

output COSMOS_ENDPOINT string = cosmos.outputs.endpoint
output COSMOS_DATABASE string = cosmos.outputs.databaseName
output SEARCH_ENDPOINT string = search.outputs.endpoint
output SEARCH_INDEX string = search.outputs.indexName
output SQL_SERVER string = sql.outputs.serverFqdn
output SQL_SERVER_NAME string = sql.outputs.serverName
output SQL_DATABASE string = sql.outputs.databaseName
output ENCLAVE_BLOB_ENDPOINT string = enclave.outputs.blobEndpoint
output ENCLAVE_STORAGE_NAME string = enclave.outputs.storageName
output KEY_VAULT_URI string = keyVault.outputs.uri
output SEED_TOWER_JOB_NAME string = dataSeed.outputs.name
output SEED_ENCLAVE_JOB_NAME string = enclave.outputs.seedJobName

output AZURE_OPENAI_ENDPOINT string = foundry.outputs.openAiEndpoint
output CONTENT_SAFETY_ENDPOINT string = foundry.outputs.contentSafetyEndpoint
output FOUNDRY_PROJECT_ENDPOINT string = foundry.outputs.projectEndpoint
output APPLICATIONINSIGHTS_CONNECTION_STRING string = monitoring.outputs.appInsightsConnectionString
output LOG_ANALYTICS_WORKSPACE_ID string = monitoring.outputs.workspaceCustomerId

output UI_CLIENT_ID string = uiClientId
output UI_APP_ID_URI string = uiAppIdUri
output API_CLIENT_ID string = apiClientId
output API_APP_ID_URI string = apiAppIdUri
output ENCLAVE_APP_ID_URI string = enclaveAppIdUri
output TOOLS_APP_ID_URI string = toolsAppIdUri
output PARTNERS_APP_ID_URI string = partnersAppIdUri
output ENTRA_APP_UNIQUE_NAMES string = createEntra ? entra!.outputs.uniqueNames : ''

output ORCHESTRATOR_CLIENT_ID string = ids.orchestrator.clientId
output COMMIT_API_CLIENT_ID string = ids['commit-api'].clientId
output COMMIT_API_IDENTITY_NAME string = ids['commit-api'].name
output ID_UI_PRINCIPAL_ID string = ids.ui.principalId
output ORCHESTRATOR_PRINCIPAL_ID string = ids.orchestrator.principalId
output RISK_PRINCIPAL_ID string = ids['agent-risk'].principalId
output SAFETY_PRINCIPAL_ID string = ids['agent-safety'].principalId
output NEGOTIATION_PRINCIPAL_ID string = ids['agent-negotiation'].principalId
output APIM_PRINCIPAL_ID string = ids.apim.principalId

output ENTRA_MODE string = entraMode
output LLM_MODE string = llmMode
