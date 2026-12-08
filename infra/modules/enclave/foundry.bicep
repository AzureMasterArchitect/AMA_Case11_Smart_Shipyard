// Enclave Foundry resource (08 §3.4): project shipyard-enclave, guardrail policy and the `small`
// deployment. Only id-design-agent may call it (R12); the deployer has no role here (SEC-05).
import { guardrailContentFilters, roles } from '../shared/types.bicep'

@description('Azure region.')
param location string

@description('Resource token (13 characters).')
@minLength(13)
@maxLength(13)
param resourceToken string

@description('Tags of every resource.')
param tags object

@description('Model of the `small` deployment (same model as the tower `small` deployment).')
param modelName string

@description('Model version of the `small` deployment.')
param modelVersion string

@description('Capacity of the `small` deployment (K TPM).')
param modelCapacity int

@description('Deployment SKU.')
param modelSkuName string

@description('Principal ID of id-design-agent (Cognitive Services OpenAI User, R12).')
param designAgentPrincipalId string

var accountName = 'ais-enclave-${resourceToken}'
var projectName = 'shipyard-enclave'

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
    description: 'Smart Shipyard design enclave project'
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

resource small 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: account
  name: 'small'
  sku: {
    name: modelSkuName
    capacity: modelCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: modelName
      version: modelVersion
    }
    versionUpgradeOption: 'NoAutoUpgrade'
    raiPolicyName: guardrail.name
  }
  dependsOn: [
    project
  ]
}

// R12
resource designAgentOpenAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: account
  name: guid(account.id, designAgentPrincipalId, roles.cognitiveServicesOpenAIUser)
  properties: {
    principalId: designAgentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.cognitiveServicesOpenAIUser)
  }
}

output name string = account.name
output openAiEndpoint string = 'https://${accountName}.openai.azure.com/'
