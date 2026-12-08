// Tower Foundry resource (AI Services): project, guardrail, model deployments, search connection (08 §3.4).
// Role assignments R08-R11.
import { guardrailContentFilters, roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Model deployments of this account: name, model, version, capacity (K TPM).')
param deployments { name: string, model: string, version: string, capacity: int }[]

@description('Deployment SKU of every model deployment.')
param modelSkuName string

@description('Name of the AI Search service in this resource group (project connection and R08).')
param searchServiceName string

@description('Principal ID of id-agent-risk (Cognitive Services OpenAI User, R09).')
param riskPrincipalId string

@description('Principal ID of id-orchestrator (Cognitive Services OpenAI User, R09).')
param orchestratorPrincipalId string

@description('Principal ID of id-agent-negotiation (Cognitive Services User for Prompt Shields, R10).')
param negotiationPrincipalId string

@description('Object ID of the deployer (R09, R11).')
param principalId string

@description('Principal type of the deployer.')
@allowed(['User', 'ServicePrincipal'])
param principalType string

var accountName = 'ais-tower-${resourceToken}'
var projectName = 'shipyard-tower'

resource search 'Microsoft.Search/searchServices@2025-05-01' existing = {
  name: searchServiceName
}

resource account 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: accountName
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    customSubDomainName: accountName
    allowProjectManagement: true
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: account
  name: projectName
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: projectName
    description: 'Smart Shipyard control tower project'
  }
}

resource guardrail 'Microsoft.CognitiveServices/accounts/raiPolicies@2025-06-01' = {
  parent: account
  name: 'shipyard-guardrail'
  properties: {
    basePolicyName: 'Microsoft.DefaultV2'
    contentFilters: guardrailContentFilters
  }
}

@batchSize(1)
resource modelDeployments 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = [
  for deployment in deployments: {
    parent: account
    name: deployment.name
    sku: {
      name: modelSkuName
      capacity: deployment.capacity
    }
    properties: {
      model: {
        format: 'OpenAI'
        name: deployment.model
        version: deployment.version
      }
      versionUpgradeOption: 'NoAutoUpgrade'
      raiPolicyName: guardrail.name
    }
    dependsOn: [
      project
    ]
  }
]

resource searchConnection 'Microsoft.CognitiveServices/accounts/projects/connections@2025-06-01' = {
  parent: project
  name: 'shipyard-search'
  properties: {
    category: 'CognitiveSearch'
    target: 'https://${search.name}.search.windows.net'
    authType: 'AAD'
    isSharedToAll: true
    metadata: {
      ApiType: 'Azure'
      ResourceId: search.id
      location: location
    }
  }
}

var accountAssignments = [
  { principalId: riskPrincipalId, principalType: 'ServicePrincipal', roleId: roles.cognitiveServicesOpenAIUser }
  { principalId: orchestratorPrincipalId, principalType: 'ServicePrincipal', roleId: roles.cognitiveServicesOpenAIUser }
  { principalId: principalId, principalType: principalType, roleId: roles.cognitiveServicesOpenAIUser }
  { principalId: negotiationPrincipalId, principalType: 'ServicePrincipal', roleId: roles.cognitiveServicesUser }
  { principalId: principalId, principalType: principalType, roleId: roles.azureAIUser }
]

resource accountRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for assignment in accountAssignments: {
    scope: account
    name: guid(account.id, assignment.principalId, assignment.roleId)
    properties: {
      principalId: assignment.principalId
      principalType: assignment.principalType
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', assignment.roleId)
    }
  }
]

// R08: the project identity reads the index through the Foundry IQ connection.
resource projectSearchRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for roleId in [roles.searchIndexDataReader, roles.searchServiceContributor]: {
    scope: search
    name: guid(search.id, project.id, roleId)
    properties: {
      principalId: project.identity.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleId)
    }
  }
]

output name string = account.name
output openAiEndpoint string = 'https://${accountName}.openai.azure.com/'
output contentSafetyEndpoint string = 'https://${accountName}.cognitiveservices.azure.com/'
output projectEndpoint string = 'https://${accountName}.services.ai.azure.com/api/projects/${projectName}'
